const { app, BrowserWindow, ipcMain, shell, dialog, Tray, Menu, Notification } = require("electron");
const os = require("os");
const path = require("path");
const fs = require("fs");
const http = require("http");
const { spawn } = require("child_process");

let mainWindow;
let pythonProcess;
let tray = null;
let quitting = false;
let toldAboutTray = false;
const startHidden = process.argv.includes("--hidden");

// Desktop-only settings: keep running in the tray when the window closes (so
// routines keep running), and start Asrār when the user logs in.
const settingsPath = () => path.join(app.getPath("userData"), "asrar-desktop.json");
function readSettings() {
  try { return { keepRunning: true, startAtLogin: false, ...JSON.parse(fs.readFileSync(settingsPath(), "utf8")) }; }
  catch { return { keepRunning: true, startAtLogin: false }; }
}
function writeSettings(settings) {
  fs.mkdirSync(path.dirname(settingsPath()), { recursive: true });
  fs.writeFileSync(settingsPath(), JSON.stringify(settings, null, 2));
}

// Linux has no login-item API: use a per-user autostart entry (no sudo).
const autostartFile = () => path.join(os.homedir(), ".config", "autostart", "asrar.desktop");
function quoteExec(value) { return `"${String(value).replace(/(["\\`$])/g, "\\$1")}"`; }
function setStartAtLogin(enabled) {
  if (process.platform === "linux") {
    if (!enabled) { fs.rmSync(autostartFile(), { force: true }); return; }
    const command = [process.execPath, ...(app.isPackaged ? [] : [app.getAppPath()]), "--hidden"].map(quoteExec).join(" ");
    fs.mkdirSync(path.dirname(autostartFile()), { recursive: true });
    fs.writeFileSync(autostartFile(), [
      "[Desktop Entry]", "Type=Application", "Name=Asrār", "Comment=Runs your Asrār routines in the background",
      `Exec=${command}`, "X-GNOME-Autostart-enabled=true", "Terminal=false", "",
    ].join("\n"));
    return;
  }
  app.setLoginItemSettings({ openAtLogin: enabled, args: ["--hidden"] });
}

function showWindow() {
  if (!mainWindow) { createWindow(); return; }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function createTray() {
  if (tray) return;
  try {
    tray = new Tray(path.join(__dirname, "tray.png"));
    tray.setToolTip("Asrār");
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: "Open Asrār", click: showWindow },
      { type: "separator" },
      { label: "Quit Asrār", click: () => { quitting = true; app.quit(); } },
    ]));
    tray.on("click", showWindow);
  } catch (error) {
    console.error("Tray unavailable:", error.message);
    tray = null;
  }
}
const projectRoot = path.resolve(__dirname, "../../");
const builtURL = "http://127.0.0.1:8000/desktop/";
// Development loads the Vite server; when it isn't running (for example when
// started at login) the build the backend serves is used instead.
let desktopURL = app.isPackaged ? builtURL : "http://localhost:5173";
function reachable(url) {
  return new Promise(resolve => {
    const request = http.get(url, response => { response.resume(); resolve(response.statusCode < 500); });
    request.setTimeout(800, () => { request.destroy(); resolve(false); });
    request.on("error", () => resolve(false));
  });
}

function health() {
  return new Promise(resolve => {
    const request = http.get("http://127.0.0.1:8000/health", response => {
      response.resume(); resolve(response.statusCode === 200);
    });
    request.setTimeout(600, () => { request.destroy(); resolve(false); });
    request.on("error", () => resolve(false));
  });
}

async function startPythonBackend() {
  if (await health()) return;
  const venv = path.join(projectRoot, process.platform === "win32" ? "venv/Scripts/python.exe" : "venv/bin/python");
  pythonProcess = spawn(fs.existsSync(venv) ? venv : process.platform === "win32" ? "python" : "python3", [path.join(projectRoot, "main.py")], { cwd: projectRoot });
  pythonProcess.stdout.on("data", d => console.log(`[backend] ${d}`));
  pythonProcess.stderr.on("data", d => console.error(`[backend] ${d}`));
  pythonProcess.on("error", e => console.error("Backend could not start:", e.message));
  for (let attempt = 0; attempt < 40; attempt++) {
    if (await health()) return;
    await new Promise(resolve => setTimeout(resolve, 250));
  }
}

function openSecureLink(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) throw new Error("Invalid external address");
    return shell.openExternal(url.href);
  } catch { return Promise.reject(new Error("Only secure web links may be opened")); }
}

function trustedFrame(event) {
  const url = event.senderFrame?.url;
  return url && new URL(url).origin === new URL(desktopURL).origin;
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440, height: 920, minWidth: 760, minHeight: 600,
    frame: false, titleBarStyle: "hidden", transparent: true,
    backgroundColor: "#00000000", roundedCorners: true,
    icon: path.join(__dirname, "icon.png"),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    openSecureLink(url).catch(() => {});
    return { action: "deny" };
  });
  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (new URL(url).origin !== new URL(desktopURL).origin) event.preventDefault();
  });
  mainWindow.on("close", event => {
    // Hide instead of quitting, so routines keep running; the tray brings it back.
    if (quitting || !tray || !readSettings().keepRunning) return;
    event.preventDefault();
    mainWindow.hide();
    if (!toldAboutTray && Notification.isSupported()) {
      toldAboutTray = true;
      new Notification({ title: "Asrār is still running", body: "Routines keep running. Open or quit Asrār from its tray icon." }).show();
    }
  });
  mainWindow.on("closed", () => { mainWindow = null; });
  mainWindow.loadURL(desktopURL);
  if (startHidden && tray) mainWindow.once("ready-to-show", () => mainWindow.hide());
}

// One Asrār at a time: launching it again shows the running one.
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", showWindow);
  app.whenReady().then(async () => {
    await startPythonBackend();
    if (!app.isPackaged && !(await reachable(desktopURL))) desktopURL = builtURL;
    createTray();
    createWindow();
  });
}
app.on("window-all-closed", () => { if (process.platform !== "darwin" && (!tray || !readSettings().keepRunning)) app.quit(); });
app.on("activate", () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); else showWindow(); });
app.on("before-quit", () => { quitting = true; if (pythonProcess) pythonProcess.kill(); });
ipcMain.handle("desktop-settings", event => {
  if (!trustedFrame(event)) throw new Error("Untrusted window");
  return { ...readSettings(), trayAvailable: !!tray };
});
ipcMain.handle("set-desktop-settings", (event, changes) => {
  if (!trustedFrame(event)) throw new Error("Untrusted window");
  const settings = readSettings();
  if (typeof changes?.keepRunning === "boolean") settings.keepRunning = changes.keepRunning;
  if (typeof changes?.startAtLogin === "boolean") {
    setStartAtLogin(changes.startAtLogin);
    settings.startAtLogin = changes.startAtLogin;
  }
  writeSettings(settings);
  return { ...settings, trayAvailable: !!tray };
});
ipcMain.on("minimize", event => { if (trustedFrame(event)) mainWindow.minimize(); });
ipcMain.on("maximize", event => { if (trustedFrame(event)) mainWindow.isMaximized() ? mainWindow.unmaximize() : mainWindow.maximize(); });
ipcMain.on("close", event => { if (trustedFrame(event)) mainWindow.close(); });
ipcMain.handle("open-external", (event, url) => {
  if (!trustedFrame(event)) throw new Error("Untrusted window");
  return openSecureLink(url);
});
ipcMain.handle("choose-workspace", async event => {
  if (!trustedFrame(event)) throw new Error("Untrusted window");
  const result = await dialog.showOpenDialog(mainWindow, { title: "Choose an Asrār workspace", properties: ["openDirectory"] });
  return result.canceled ? null : result.filePaths[0];
});
ipcMain.handle("choose-context-files", async event => {
  if (!trustedFrame(event)) throw new Error("Untrusted window");
  const result = await dialog.showOpenDialog(mainWindow, { title: "Add files from your workspace", properties: ["openFile", "multiSelections"] });
  return result.canceled ? [] : result.filePaths.slice(0, 8);
});
