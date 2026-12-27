// Keeps Asrār's window working when the system kills its page process. On
// Linux that usually means the computer ran out of memory: earlyoom and the
// kernel's out-of-memory killer pick Chromium page processes first.
const fs = require("fs");

const RELOADS = 3;          // reloads allowed...
const PERIOD_MS = 60_000;   // ...within this long, before asking the user what to do

// Chromium marks page processes as the first thing to kill when memory runs out
// (oom_score_adj 300). Losing the window loses what's on screen and frees little
// memory, so give its page the main process's own value: the lowest an app may
// set without root.
function lowerKillPriority(contents) {
  if (process.platform !== "linux" || contents.isDestroyed()) return;
  try {
    const pid = contents.getOSProcessId();
    const own = fs.readFileSync("/proc/self/oom_score_adj", "utf8").trim();
    if (pid && Number(fs.readFileSync(`/proc/${pid}/oom_score_adj`, "utf8")) > Number(own)) {
      fs.writeFileSync(`/proc/${pid}/oom_score_adj`, own);
    }
  } catch { /* not allowed, or the process is gone: keep Chromium's value */ }
}

// Reload the window's page when its process dies, instead of leaving the window
// blank. The backend keeps running, so chats are still there. If the page keeps
// dying, stop and call onGiveUp, so reloading doesn't add to the memory pressure.
function keepPageAlive(win, { onGiveUp, delay = 1000 } = {}) {
  const contents = win.webContents;
  let reloads = [];
  const lower = () => lowerKillPriority(contents);
  contents.on("did-finish-load", lower);
  win.on("show", lower);
  win.on("focus", lower);
  contents.on("render-process-gone", (_event, details) => {
    if (details.reason === "clean-exit" || win.isDestroyed()) return;
    const now = Date.now();
    reloads = reloads.filter(time => now - time < PERIOD_MS);
    if (reloads.length >= RELOADS) {
      reloads = [];
      onGiveUp?.(details);
      return;
    }
    reloads.push(now);
    setTimeout(() => { if (!win.isDestroyed()) contents.reload(); }, delay);
  });
}

module.exports = { keepPageAlive, lowerKillPriority };
