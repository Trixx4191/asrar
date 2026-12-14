"""Optional Tor routing, so Asrār can reach the deep and dark web.

`.onion` addresses only resolve over Tor, so any fetch of one is routed through
the local Tor SOCKS proxy automatically. Clearnet traffic stays direct unless
the user turns on "route everything through Tor" (for anonymity).

Needs a Tor daemon running locally (it exposes a SOCKS5 proxy, by default on
127.0.0.1:9050). Install it with your package manager, e.g. `sudo apt install tor`,
then start it (`sudo systemctl start tor`, or just run `tor`). Tor Browser's own
daemon listens on 9150 instead — point ASRAR_TOR_PROXY / the tor_proxy setting there.
"""
import os
import socket
from urllib.parse import urlsplit

DEFAULT_PROXY = "socks5://127.0.0.1:9050"


def proxy_url() -> str:
    """The configured Tor SOCKS proxy (env override, then setting, then default)."""
    env = os.environ.get("ASRAR_TOR_PROXY")
    if env:
        return env
    try:
        from core import preferences
        return (getattr(preferences.load_preferences(), "tor_proxy", "") or DEFAULT_PROXY)
    except Exception:
        return DEFAULT_PROXY


def route_all() -> bool:
    """Whether every web request (not just .onion) should go through Tor."""
    if os.environ.get("ASRAR_TOR_ALL") == "1":
        return True
    try:
        from core import preferences
        return bool(getattr(preferences.load_preferences(), "tor_enabled", False))
    except Exception:
        return False


def is_onion(url: str) -> bool:
    """True if the URL points at a Tor hidden service (a .onion host)."""
    try:
        host = urlsplit(url if "://" in url else "http://" + url).hostname or ""
    except Exception:
        return False
    return host.endswith(".onion")


def proxy_for(url: str) -> str | None:
    """The SOCKS proxy to use for this URL, or None for a direct connection.
    .onion always goes through Tor; clearnet only when route_all() is on."""
    if is_onion(url) or route_all():
        return proxy_url()
    return None


def available(proxy: str | None = None) -> bool:
    """Is the Tor SOCKS proxy actually listening? (So we can fail with a clear
    message instead of an opaque connection error.)"""
    proxy = proxy or proxy_url()
    parts = urlsplit(proxy)
    host, port = parts.hostname or "127.0.0.1", parts.port or 9050
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def unreachable_message(proxy: str | None = None) -> str:
    """A user-facing explanation for when Tor is needed but not running."""
    proxy = proxy or proxy_url()
    return (
        f"This is a Tor (.onion) address, but no Tor proxy is reachable at {proxy}. "
        "Install Tor (e.g. `sudo apt install tor`) and start it (`sudo systemctl start tor`, "
        "or run `tor`), then try again. If you use the Tor Browser daemon, set "
        "ASRAR_TOR_PROXY=socks5://127.0.0.1:9150."
    )


# Reputable Tor search engine that excludes abuse/CSAM from its index.
AHMIA_ONION = "juhanurmihxlp77nkq76byazcldy2hlmovfu2epvl5ankdibsot4csyd.onion"
