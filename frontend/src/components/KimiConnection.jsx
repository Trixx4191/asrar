import { useEffect, useState } from "react";
import { api, openExternal } from "../api";

export default function KimiConnection({ connection, refresh, onUse }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [opened, setOpened] = useState(null);
  const login = connection?.login;
  useEffect(() => {
    if (!login) return;
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  }, [!!login, refresh]);
  useEffect(() => {
    if (login?.authUrl && login.authUrl !== opened) {
      setOpened(login.authUrl);
      openExternal(login.authUrl).catch(e => setError(e.message));
    }
  }, [login?.authUrl, opened]);
  async function action(name) {
    setBusy(true); setError("");
    try {
      await api(`/connections/kimi/${name}`, { method: "POST" });
      if (name === "login") setOpened(null);
      await refresh();
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <section className="connection-card featured">
    <div className="connection-card-top"><div className="provider-mark">K</div><div><h2>Kimi</h2></div><span className={`connection-status ${connection?.connected ? "connected" : ""}`}>{connection?.connected ? "Connected" : "Not connected"}</span></div>
    <div className="button-row">
      {connection?.connected && !login ? <><button className="primary-btn" onClick={onUse}>Use in chat →</button><button className="secondary-btn" disabled={busy || !!connection.active_turns} onClick={() => action("logout")}>Sign out</button></> : <button className="primary-btn" disabled={busy || !connection?.installed || !!login} onClick={() => action("login")}>Sign in with Kimi</button>}
      <button className="secondary-btn" disabled={busy} onClick={refresh}>Refresh</button>
    </div>
    {connection && !connection.installed && <div className="notice">Kimi CLI missing. Install with <code>uv tool install kimi-cli</code>.</div>}
    {login && <div className="login-panel" role="status"><strong>Finish sign-in</strong><p>{login.authUrl ? "Continue in your browser." : "Preparing sign-in…"}</p><div className="button-row">{login.authUrl && <button className="secondary-btn" onClick={() => openExternal(login.authUrl).catch(e => setError(e.message))}>Open Kimi sign-in ↗</button>}<button className="secondary-btn" disabled={busy} onClick={() => action("login/cancel")}>Cancel</button></div></div>}
    {(error || connection?.message) && <div className="error-banner" role="alert">{error || connection.message}</div>}
  </section>;
}
