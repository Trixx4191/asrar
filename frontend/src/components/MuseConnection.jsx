import { useEffect, useState } from "react";
import { api, openExternal } from "../api";

export default function MuseConnection({ connection, refresh, onUse }) {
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
    if (login?.authUrl && login.loginId !== opened) {
      setOpened(login.loginId);
      openExternal(login.authUrl).catch(e => setError(e.message));
    }
  }, [login?.authUrl, login?.loginId, opened]);
  async function action(name) {
    setBusy(true); setError("");
    try {
      await api(`/connections/muse/${name}`, { method: "POST" });
      if (name === "login") setOpened(null);
      await refresh();
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <section className="connection-card featured">
    <div className="connection-card-top"><div className="provider-mark">M</div><div><h2>Muse</h2></div><span className={`connection-status ${connection?.connected ? "connected" : ""}`}>{connection?.connected ? "Connected" : "Not connected"}</span></div>
    {connection?.connected && !login ? <><div className="account-identity"><strong>{connection.account?.label || "Meta account"}</strong></div><div className="button-row"><button className="primary-btn" onClick={onUse}>Use in chat →</button><button className="secondary-btn" disabled={busy || !!connection.active_turns} onClick={() => action("reconnect")}>Reconnect</button><button className="secondary-btn" disabled={busy || !!connection.active_turns} onClick={() => action("logout")}>Sign out</button></div></> : <div className="button-row"><button className="primary-btn" disabled={busy || !connection?.installed || !!login} onClick={() => action("login")}>Sign in</button><button className="secondary-btn" disabled={busy} onClick={refresh}>Refresh</button></div>}
    {connection && !connection.installed && <div className="notice">Muse CLI missing. Set <code>ASRAR_MUSE_BIN</code> or install the CLI.</div>}
    {login && <div className="login-panel" role="status"><strong>Finish sign-in</strong><p>Enter this code on the verification page:</p><div className="device-code">{login.userCode}</div><div className="button-row"><button className="secondary-btn" disabled={!login.authUrl} onClick={() => openExternal(login.authUrl).catch(e => setError(e.message))}>Open Meta sign-in ↗</button><button className="secondary-btn" disabled={busy} onClick={() => action("login/cancel")}>Cancel</button></div></div>}
    {(error || connection?.message) && <div className="error-banner" role="alert">{error || connection.message}</div>}
  </section>;
}
