"""Connect Asrār to messaging apps through MCP servers: scripts/connect-messaging.

    scripts/connect-messaging status
    scripts/connect-messaging telegram | discord | slack | signal | whatsapp
    scripts/connect-messaging remove <name>

Each command installs the app's MCP server under Asrār's data folder
(~/.local/share/Asrar/mcp-servers), walks you through the one step only you
can do (a token, a phone code, a QR scan), saves the credentials, adds the
server to config/mcp_servers.json and checks that it connects. Run it again
to update the server or log in again; it keeps what is already set up.

These servers act as you (or your bot) in the app. Messages from other
people are text the agent reads, so treat what it is asked to do with them
the way you'd treat any instruction from a stranger. Each command offers a
read-only choice.

Where credentials go: tokens Asrār passes to a server (Discord, Slack) are
added to Asrār's .env; logins a server keeps itself (Telegram's session,
Signal's and WhatsApp's linked devices) stay in that server's own folder.

Not used with Telegram's bot (Settings → Telegram): that lets you talk to
Asrār; the Telegram server here lets Asrār read and send messages in your
own account.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from core import mcp_tools  # noqa: E402

ASRAR_ENV = ROOT / ".env"
DATA = mcp_tools.AUTH_PATH.parent
SERVERS = DATA / "mcp-servers"
LOCAL_BIN = Path.home() / ".local" / "bin"
PLATFORMS = ("telegram", "discord", "slack", "signal", "whatsapp")

REPOS = {
    "telegram": "https://github.com/chigwell/telegram-mcp.git",
    "discord": "https://github.com/SaseQ/discord-mcp.git",
    "whatsapp": "https://github.com/verygoodplugins/whatsapp-mcp.git",
}


class SetupError(Exception):
    pass


# ─────────────────────────────────────────────────────────────
# Small helpers
# ─────────────────────────────────────────────────────────────

def say(text: str = "") -> None:
    print(text, flush=True)


def step(text: str) -> None:
    print(f"\n▸ {text}", flush=True)


def ask(prompt: str, *, pattern: str | None = None, optional: bool = False, secret: bool = False) -> str:
    while True:
        try:
            value = (getpass.getpass(f"  {prompt}: ") if secret else input(f"  {prompt}: ")).strip()
        except EOFError:
            raise SetupError("No answer given (is this running in a terminal?).") from None
        if not value and optional:
            return ""
        if value and (pattern is None or re.fullmatch(pattern, value)):
            return value
        say("  That doesn't look right; try again (Ctrl+C to quit).")


def confirm(prompt: str, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    try:
        answer = input(f"  {prompt} [{hint}]: ").strip().lower()
    except EOFError:
        return default
    return default if not answer else answer.startswith("y")


def need(program: str, hint: str = "") -> str:
    found = shutil.which(program) or (str(LOCAL_BIN / program) if (LOCAL_BIN / program).exists() else None)
    if not found:
        raise SetupError(f"{program} is not installed.{' ' + hint if hint else ''}")
    return found


def run(command: list, cwd: Path | None = None, *, check: bool = True, env: dict | None = None) -> int:
    say(f"  $ {' '.join(str(part) for part in command)}")
    result = subprocess.run([str(part) for part in command], cwd=cwd, env={**os.environ, **(env or {})})
    if check and result.returncode != 0:
        raise SetupError(f"{Path(str(command[0])).name} failed (exit {result.returncode}).")
    return result.returncode


def clone(name: str) -> Path:
    git = need("git")
    folder = SERVERS / f"{name}-mcp"
    SERVERS.mkdir(parents=True, exist_ok=True)
    if (folder / ".git").is_dir():
        step(f"Updating the {name} server")
        run([git, "-C", folder, "pull", "--ff-only"], check=False)
    else:
        step(f"Downloading the {name} server")
        run([git, "clone", "--depth", "1", REPOS[name], folder])
    return folder


def read_env(path: Path) -> dict[str, str]:
    values = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return values
    for line in lines:
        match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if match:
            values[match.group(1)] = match.group(2).strip().strip('"').strip("'")
    return values


def edit_env(path: Path, updates: dict[str, str | None]) -> None:
    """Set (or, with None, remove) keys in a .env file, keeping everything else."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    done, out = set(), []
    for line in lines:
        match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        key = match.group(1) if match else None
        if key in updates:
            if key not in done and updates[key] is not None:
                out.append(f"{key}={updates[key]}")
            done.add(key)
            continue
        out.append(line)
    new = [f"{key}={value}" for key, value in updates.items() if key not in done and value is not None]
    if new:
        if out and out[-1].strip():
            out.append("")
        out += new
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass  # e.g. a Windows-formatted drive without Unix permissions
    for key, value in updates.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def register(name: str, command: str, args: list[str], *, env: dict | None = None,
             env_refs: tuple[str, ...] = (), cwd: Path | None = None) -> None:
    """Add or replace the server in config/mcp_servers.json, then try it."""
    item: dict = {"transport": "stdio", "auth": "none", "command": command, "args": [str(a) for a in args]}
    env_map = dict(env or {})
    env_map.update({key: f"${{{key}}}" for key in env_refs})
    if env_map:
        item["env"] = env_map
    if cwd:
        item["cwd"] = str(cwd)
    mcp_tools._validate_server(name, item)
    config = mcp_tools._read_config_document()
    config["mcpServers"][name] = item
    mcp_tools._write_config_document(config)
    step(f"Checking that Asrār can use the {name} server")
    result = asyncio.run(mcp_tools.test_server(name))
    if result["status"] == "connected":
        tools = result["tools"]
        say(f"  ✓ Connected: {len(tools)} tools ({', '.join(tools[:6])}{'…' if len(tools) > 6 else ''}).")
        say(f"  Asrār's agent can now use them; they show as mcp_{name}_<tool>. See Settings → MCP servers.")
    else:
        say(f"  ✗ Added, but it didn't connect yet ({result['status']}: {result.get('reason') or 'no details'}).")
        say(f"  Fix the cause and run: scripts/connect-messaging {name}")


def registered() -> dict:
    try:
        return mcp_tools._read_config_document()["mcpServers"]
    except mcp_tools.MCPConfigurationError:
        return {}


# ─────────────────────────────────────────────────────────────
# Telegram (your own account, MTProto)
# ─────────────────────────────────────────────────────────────

def install_telegram() -> tuple[str, Path]:
    uv = need("uv", "Install it: curl -LsSf https://astral.sh/uv/install.sh | sh")
    folder = clone("telegram")
    step("Installing its Python packages")
    run([uv, "sync"], cwd=folder)
    env_file = folder / ".env"
    if not env_file.exists() and (folder / ".env.example").exists():
        shutil.copy(folder / ".env.example", env_file)
        env_file.chmod(0o600)
    return uv, folder


def setup_telegram(args) -> None:
    uv, folder = install_telegram()
    env_file = folder / ".env"
    values = read_env(env_file)
    if not (values.get("TELEGRAM_API_ID", "").isdigit() and values.get("TELEGRAM_API_HASH")) or args.again:
        step("Your Telegram API ID and hash")
        say("  Open https://my.telegram.org/apps, sign in with your phone number, create an app")
        say("  (any name and short name; platform: Desktop) and copy “App api_id” and “App api_hash”.")
        edit_env(env_file, {
            "TELEGRAM_API_ID": ask("api_id", pattern=r"\d{3,12}"),
            "TELEGRAM_API_HASH": ask("api_hash (hidden)", pattern=r"[0-9a-fA-F]{32}", secret=True),
        })
    if not read_env(env_file).get("TELEGRAM_SESSION_STRING") or args.again:
        step("Log in to Telegram once")
        say("  Leave the account label empty. Choose QR (scan it in Telegram → Settings → Devices →")
        say("  Link Desktop Device) or a phone code. The session is saved in the server's own .env.")
        run([uv, "run", "telegram-mcp-generate-session"], cwd=folder)
    if not read_env(env_file).get("TELEGRAM_SESSION_STRING"):
        raise SetupError(f"No session was saved in {env_file}. Run this again to log in.")
    step("What may Asrār do in your Telegram?")
    send = confirm("Let Asrār send messages as you? (No = it can only read and search)", default=True)
    edit_env(env_file, {"TELEGRAM_EXPOSED_TOOLS": None if send else "read-only"})
    os.environ.pop("TELEGRAM_EXPOSED_TOOLS", None)  # belongs to the server's .env, not Asrār's process
    say(f"  The session in {env_file} is a full login to your account: keep that file private.")
    register("telegram", uv, ["--directory", folder, "run", "telegram-mcp"], cwd=folder)


# ─────────────────────────────────────────────────────────────
# Discord (a bot)
# ─────────────────────────────────────────────────────────────

def _docker_running(docker: str | None) -> bool:
    return bool(docker) and subprocess.run([docker, "info"], capture_output=True).returncode == 0


def setup_discord(args) -> None:
    if not os.environ.get("DISCORD_TOKEN") or args.again:
        step("Your Discord bot's token")
        say("  1. Open https://discord.com/developers/applications → New Application → Bot.")
        say("  2. Turn on “Message Content Intent” and “Server Members Intent”, then Reset Token and copy it.")
        say("  3. OAuth2 → URL Generator: tick “bot”, give it the permissions it should have, open the link")
        say("     and add the bot to your server.")
        token = ask("Bot token (hidden)", pattern=r"[A-Za-z0-9_.-]{50,100}", secret=True)
        guild = ask("Default server ID (optional; right-click the server → Copy Server ID)", pattern=r"\d{15,22}", optional=True)
        edit_env(ASRAR_ENV, {"DISCORD_TOKEN": token, "DISCORD_GUILD_ID": guild or None})
    refs = ("DISCORD_TOKEN",) + (("DISCORD_GUILD_ID",) if os.environ.get("DISCORD_GUILD_ID") else ())
    kind, program, extra = install_discord()
    if kind == "jar":
        register("discord", program, ["-jar", extra], env_refs=refs, cwd=extra.parent.parent)
        return
    docker_args = ["run", "--rm", "-i"] + [part for ref in refs for part in ("-e", ref)] + [extra]
    register("discord", program, docker_args, env_refs=refs)
    say("  Docker has to be running whenever Asrār uses Discord.")


MAVEN_VERSION = "3.9.9"
MAVEN_URL = f"https://archive.apache.org/dist/maven/maven-3/{MAVEN_VERSION}/binaries/apache-maven-{MAVEN_VERSION}-bin.tar.gz"


def _maven(folder: Path) -> str:
    """The project's Maven wrapper, Maven on PATH, or Apache Maven fetched into Asrār's data folder."""
    wrapper = folder / "mvnw"
    if wrapper.exists():
        wrapper.chmod(0o755)
        return str(wrapper)
    if shutil.which("mvn"):
        return shutil.which("mvn")
    home = DATA / "tools" / f"apache-maven-{MAVEN_VERSION}"
    binary = home / "bin" / "mvn"
    if binary.exists():
        return str(binary)
    import hashlib
    step(f"Downloading Apache Maven {MAVEN_VERSION} (build tool, about 9 MB) into {home.parent}")
    with urllib.request.urlopen(MAVEN_URL + ".sha512", timeout=30) as response:
        expected = response.read().decode().split()[0].lower()
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / "maven.tar.gz"
        urllib.request.urlretrieve(MAVEN_URL, archive)
        if hashlib.sha512(archive.read_bytes()).hexdigest() != expected:
            raise SetupError("The Maven download didn't match its checksum; try again later.")
        home.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive) as bundle:
            bundle.extractall(home.parent, filter="data")
    if not binary.exists():
        raise SetupError("The Maven download had no mvn program in it.")
    binary.chmod(0o755)
    return str(binary)


def install_discord():
    """("jar", java, jar path) when it can be built here, else ("docker", docker, image)."""
    java = shutil.which("java")
    folder = clone("discord")
    if java:
        maven = _maven(folder)
        step("Building the server (the first build downloads its libraries and takes a few minutes)")
        run([maven, "-q", "-DskipTests", "package"], cwd=folder)
        jars = [jar for jar in (folder / "target").glob("*.jar")
                if not jar.name.endswith(("-plain.jar", "-sources.jar")) and not jar.name.startswith("original-")]
        if not jars:
            raise SetupError("The build finished but made no jar in target/.")
        return "jar", java, max(jars, key=lambda item: item.stat().st_mtime)
    docker = shutil.which("docker")
    if not _docker_running(docker):
        raise SetupError("Building needs Java 17 or newer (sudo apt install default-jdk), or start Docker and run this again.")
    step("Pulling the server image")
    run([docker, "pull", "saseq/discord-mcp:latest"])
    return "docker", docker, "saseq/discord-mcp:latest"


# ─────────────────────────────────────────────────────────────
# Slack (a user or bot token)
# ─────────────────────────────────────────────────────────────

def setup_slack(args) -> None:
    have = os.environ.get("SLACK_MCP_XOXP_TOKEN") or os.environ.get("SLACK_MCP_XOXB_TOKEN")
    if not have or args.again:
        step("A Slack token for your workspace")
        say("  1. Open https://api.slack.com/apps → Create New App → From scratch, pick the workspace.")
        say("  2. OAuth & Permissions → User Token Scopes: channels:history, channels:read, groups:history,")
        say("     groups:read, im:history, im:read, mpim:history, mpim:read, users:read, search:read,")
        say("     and chat:write if Asrār may post.")
        say("  3. Install to Workspace, then copy the “User OAuth Token” (xoxp-…).")
        say("     (A bot token, xoxb-…, also works but only sees channels the bot is in, and can't search.)")
        token = ask("Token (hidden)", pattern=r"xox[pb]-[A-Za-z0-9-]{20,}", secret=True)
        user = token.startswith("xoxp-")
        edit_env(ASRAR_ENV, {"SLACK_MCP_XOXP_TOKEN": token if user else None,
                             "SLACK_MCP_XOXB_TOKEN": None if user else token})
    send = confirm("Let Asrār post messages in Slack? (No = read and search only)",
                   default=os.environ.get("SLACK_MCP_ADD_MESSAGE_TOOL", "true") != "")
    edit_env(ASRAR_ENV, {"SLACK_MCP_ADD_MESSAGE_TOOL": "true" if send else None})
    binary = install_slack()
    token_var = "SLACK_MCP_XOXP_TOKEN" if os.environ.get("SLACK_MCP_XOXP_TOKEN") else "SLACK_MCP_XOXB_TOKEN"
    refs = (token_var,) + (("SLACK_MCP_ADD_MESSAGE_TOOL",) if send else ())
    register("slack", str(binary), ["--transport", "stdio"], env_refs=refs,
             env={"PATH": f"{Path(need('npm')).parent}:{os.environ.get('PATH', '')}"})


def install_slack() -> Path:
    npm = need("npm", "Install Node.js.")
    folder = SERVERS / "slack-mcp"
    folder.mkdir(parents=True, exist_ok=True)
    step("Installing the server")
    version = subprocess.run([npm, "view", "slack-mcp-server", "version"], capture_output=True, text=True).stdout.strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+[\w.-]*", version):
        raise SetupError("Couldn't find slack-mcp-server on npm.")
    run([npm, "install", "--prefix", folder, "--no-audit", "--no-fund", f"slack-mcp-server@{version}"])
    binary = folder / "node_modules" / ".bin" / "slack-mcp-server"
    if not binary.exists():
        raise SetupError("slack-mcp-server installed without its program.")
    return binary


# ─────────────────────────────────────────────────────────────
# Signal (a linked device, like Signal Desktop)
# ─────────────────────────────────────────────────────────────

def _install_signal_cli() -> str:
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        raise SetupError("Install signal-cli yourself (https://github.com/AsamK/signal-cli), then run this again.")
    step("Installing signal-cli (Signal's command-line client) in ~/.local")
    with urllib.request.urlopen("https://api.github.com/repos/AsamK/signal-cli/releases/latest", timeout=30) as response:
        release = json.load(response)
    version = str(release["tag_name"]).lstrip("v")
    asset = next((item for item in release.get("assets", [])
                  if item.get("name") == f"signal-cli-{version}-Linux-native.tar.gz"), None)
    if not asset:
        raise SetupError(f"signal-cli {version} has no Linux build to download.")
    target = Path.home() / ".local" / "opt" / f"signal-cli-{version}"
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / asset["name"]
        say(f"  downloading {asset['name']} ({int(asset.get('size', 0)) // (1024 * 1024)} MB)")
        urllib.request.urlretrieve(asset["browser_download_url"], archive)
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive) as bundle:
            bundle.extractall(target, filter="data")
    binary = next((path for path in target.rglob("signal-cli") if path.is_file()), None)
    if not binary:
        raise SetupError("The signal-cli download had no program in it.")
    binary.chmod(0o755)
    LOCAL_BIN.mkdir(parents=True, exist_ok=True)
    link = LOCAL_BIN / "signal-cli"
    link.unlink(missing_ok=True)
    link.symlink_to(binary)
    say(f"  ✓ signal-cli {version} → {link}")
    return str(link)


def install_signal() -> tuple[str, Path]:
    uv = need("uv", "Install it: curl -LsSf https://astral.sh/uv/install.sh | sh")
    cli = shutil.which("signal-cli") or (str(LOCAL_BIN / "signal-cli") if (LOCAL_BIN / "signal-cli").exists() else None)
    cli = cli or _install_signal_cli()
    step("Installing the Signal MCP server")
    run([uv, "tool", "install", "--upgrade", "signal-mcp"])
    tool_bin = subprocess.run([uv, "tool", "dir", "--bin"], capture_output=True, text=True).stdout.strip()
    server = Path(tool_bin) / "signal-mcp" if tool_bin else Path(need("signal-mcp"))
    if not server.exists():
        raise SetupError("signal-mcp installed without its program.")
    return cli, server


def setup_signal(args) -> None:
    cli, server = install_signal()
    accounts = subprocess.run([cli, "listAccounts"], capture_output=True, text=True).stdout.strip()
    if not accounts or args.again:
        step("Link Asrār to your Signal account")
        say("  On your phone: Signal → Settings → Linked devices → + (Link new device), then scan the")
        say("  QR code below. Asrār becomes a linked device, like Signal Desktop.")
        run([cli, "link", "--name", "Asrar"])
    send = confirm("Let Asrār send Signal messages? (No = read and search only)", default=True)
    env = {"PATH": f"{Path(cli).parent}:{os.environ.get('PATH', '')}", "SIGNAL_MCP_NO_ADMIN_TOOLS": "1"}
    if not send:
        env["SIGNAL_MCP_READONLY"] = "1"
    say("  signal-cli only fetches new messages when asked; keep it up to date (releases older than")
    say("  about two months stop working): run this command again to update.")
    register("signal", str(server), ["serve"], env=env)


# ─────────────────────────────────────────────────────────────
# WhatsApp (unofficial: a linked device through WhatsApp Web)
# ─────────────────────────────────────────────────────────────

SERVICE = "asrar-whatsapp-bridge"


def install_whatsapp() -> tuple[str, Path, Path]:
    go = shutil.which("go")
    if not go:
        raise SetupError("WhatsApp's bridge is written in Go, which isn't installed. Install it with:\n"
                         "    sudo apt install golang-go\nthen run this again.")
    found = re.search(r"go(\d+)\.(\d+)", subprocess.run([go, "version"], capture_output=True, text=True).stdout)
    if not found or (int(found.group(1)), int(found.group(2))) < (1, 26):
        raise SetupError("The WhatsApp bridge needs Go 1.26 or newer.")
    uv = need("uv", "Install it: curl -LsSf https://astral.sh/uv/install.sh | sh")
    folder = clone("whatsapp")
    bridge = folder / "whatsapp-bridge"
    step("Building the WhatsApp bridge")
    run([go, "build", "-o", "whatsapp-bridge", "."], cwd=bridge, env={"CGO_ENABLED": "1"})
    step("Installing the WhatsApp MCP server's Python packages")
    run([uv, "sync"], cwd=folder / "whatsapp-mcp-server")
    return uv, folder, bridge


def setup_whatsapp(args) -> None:
    step("Before you start")
    say("  WhatsApp has no official API for personal accounts. This connects through WhatsApp Web as a")
    say("  linked device, which breaks WhatsApp's terms and can get the number banned. It also needs")
    say("  you to scan a QR code again every few weeks.")
    if not args.yes and not confirm("Connect WhatsApp anyway?", default=False):
        raise SetupError("WhatsApp not connected.")
    uv, folder, bridge = install_whatsapp()
    systemctl = shutil.which("systemctl")
    if systemctl:  # the background copy must not hold the session while we log in
        subprocess.run([systemctl, "--user", "stop", SERVICE], capture_output=True)
    if not (bridge / "store" / "whatsapp.db").exists() or args.again:
        step("Link WhatsApp")
        say("  On your phone: WhatsApp → Settings → Linked devices → Link a device, and scan the QR code.")
        say("  When the bridge says it's connected, press Ctrl+C to continue.")
        try:
            subprocess.run([str(bridge / "whatsapp-bridge")], cwd=bridge)
        except KeyboardInterrupt:
            pass
    if not (bridge / "store" / "whatsapp.db").exists():
        raise SetupError("WhatsApp wasn't linked. Run this again to scan the QR code.")
    if systemctl:
        step("Keeping the bridge running in the background")
        unit = Path.home() / ".config" / "systemd" / "user" / f"{SERVICE}.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(
            "[Unit]\nDescription=WhatsApp bridge for Asrār's WhatsApp MCP server\nAfter=network-online.target\n\n"
            f"[Service]\nWorkingDirectory={bridge}\nExecStart={bridge / 'whatsapp-bridge'}\n"
            "Restart=on-failure\nRestartSec=10\n\n[Install]\nWantedBy=default.target\n", encoding="utf-8")
        run([systemctl, "--user", "daemon-reload"])
        run([systemctl, "--user", "enable", "--now", SERVICE])
        say(f"  ✓ {SERVICE} starts when you log in (systemctl --user status {SERVICE}).")
    else:
        say(f"  Start the bridge yourself before using WhatsApp: {bridge / 'whatsapp-bridge'}")
    say(f"  The linked-device keys are in {bridge / 'store'}: keep that folder private and off cloud sync.")
    server = folder / "whatsapp-mcp-server"
    register("whatsapp", uv, ["--directory", server, "run", "main.py"], cwd=server)


# ─────────────────────────────────────────────────────────────
# Status and removal
# ─────────────────────────────────────────────────────────────

def prepare(args) -> None:
    """Download and build every server, with no questions; logins come later."""
    unknown = [name for name in args.only if name not in PLATFORMS]
    if unknown:
        raise SetupError(f"Unknown: {', '.join(unknown)}. Choose from {', '.join(PLATFORMS)}.")
    results = {}
    for name, install in (("telegram", install_telegram), ("discord", install_discord), ("slack", install_slack),
                          ("signal", install_signal), ("whatsapp", install_whatsapp)):
        if args.only and name not in args.only:
            continue
        try:
            install()
            results[name] = "ready to log in"
        except SetupError as exc:
            results[name] = f"not installed: {exc}"
    say("\nInstalled:")
    for name, result in results.items():
        say(f"  {name:<9} {result}")
    say("\nNext, for each one: scripts/connect-messaging <name>")


def status(args) -> None:
    servers = registered()
    say("Messaging MCP servers (scripts/connect-messaging <name> to set one up):\n")
    for name in PLATFORMS:
        if name not in servers:
            say(f"  {name:<9} not set up")
            continue
        result = asyncio.run(mcp_tools.test_server(name)) if args.check else None
        detail = ""
        if result:
            detail = (f"connected, {len(result['tools'])} tools" if result["status"] == "connected"
                      else f"{result['status']}: {result.get('reason') or ''}")
        say(f"  {name:<9} set up{' — ' + detail if detail else ''}")
    if not args.check:
        say("\nAdd --check to start each server and confirm it connects.")
    say("Telegram chats with Asrār itself are set up in the app: Settings → Telegram.")


def remove(args) -> None:
    try:
        mcp_tools.remove_server(args.name)
    except FileNotFoundError:
        raise SetupError(f"{args.name} isn't set up.") from None
    say(f"Removed {args.name} from Asrār's MCP servers.")
    folder = SERVERS / f"{args.name}-mcp"
    if folder.exists():
        say(f"Its files and login are still in {folder}; delete that folder to remove them too.")
    if args.name == "whatsapp" and shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "disable", "--now", SERVICE], capture_output=True)
        say(f"Stopped {SERVICE}.")
    if args.name in ("discord", "slack"):
        say("Its token is still in Asrār's .env; delete the DISCORD_* or SLACK_MCP_* lines to remove it.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="connect-messaging", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in PLATFORMS:
        item = sub.add_parser(name, help=f"connect {name.title()}")
        item.add_argument("--again", action="store_true", help="ask for credentials / log in again")
        item.add_argument("--yes", action="store_true", help="skip the risk confirmation (WhatsApp)")
    ready = sub.add_parser("prepare", help="download and build the servers now; log in later")
    ready.add_argument("only", nargs="*", metavar="name", help="just these: " + ", ".join(PLATFORMS))
    check = sub.add_parser("status", help="what is set up")
    check.add_argument("--check", action="store_true", help="start each server to confirm it connects")
    drop = sub.add_parser("remove", help="remove a server from Asrār")
    drop.add_argument("name", choices=PLATFORMS)
    args = parser.parse_args(argv)
    handlers = {"telegram": setup_telegram, "discord": setup_discord, "slack": setup_slack,
                "signal": setup_signal, "whatsapp": setup_whatsapp, "prepare": prepare, "status": status, "remove": remove}
    try:
        handlers[args.command](args)
    except SetupError as exc:
        say(f"\n✗ {exc}")
        return 1
    except KeyboardInterrupt:
        say("\nStopped.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
