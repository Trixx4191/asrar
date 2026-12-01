import { useEffect, useState } from "react";
import { api, openExternal } from "../api";
import ClaudeConnection from "./ClaudeConnection";
import KimiConnection from "./KimiConnection";
import MuseConnection from "./MuseConnection";

export default function Connections({ connection, refresh, onUseCodex, onOpenModels, claudeConnection, refreshClaude, onUseClaude, kimiConnection, refreshKimi, onUseKimi, museConnection, refreshMuse, onUseMuse }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [login, setLogin] = useState(null);
  const [usage, setUsage] = useState(null);
  const [usageError, setUsageError] = useState("");
  const [copied, setCopied] = useState(false);
  const signedIn = connection?.connected;
  useEffect(() => { setLogin(connection?.login || null); }, [connection?.login]);
  useEffect(() => {
    if (!login) return;
    const timer = setInterval(() => refresh(), 2500);
    return () => clearInterval(timer);
  }, [login, refresh]);
  useEffect(() => {
    if (!signedIn) { setUsage(null); return; }
    loadUsage();
  }, [signedIn]);
  async function loadUsage() {
    setUsageError("");
    try { setUsage(await api("/connections/codex/usage")); }
    catch (e) { setUsageError(e.message); }
  }
  async function action(kind, body) {
    setBusy(true); setError("");
    try {
      const result = await api(`/connections/codex/${kind}`, { method: "POST", body });
      if (kind === "login") {
        setLogin(result);
        if (result.authUrl) await openExternal(result.authUrl);
      } else setLogin(null);
      await refresh();
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  const buckets = usage?.rateLimitsByLimitId || (usage?.rateLimits ? { codex: usage.rateLimits } : {});
  return <div className="panel connections-page">
    <div className="panel-header"><h1>Accounts</h1></div>
    <div className="panel-body">
      <section className="connection-card featured">
        <div className="connection-card-top"><div className="provider-mark">◎</div><div><h2>ChatGPT</h2></div><span className={`connection-status ${signedIn ? "connected" : ""}`}>{signedIn ? "Connected" : "Not connected"}</span></div>
        {signedIn ? <>
          <div className="account-identity"><strong>{connection.account?.email || "ChatGPT account"}</strong><span className="pill">{connection.account?.plan || "Subscription"}</span></div>
          <div className="button-row"><button className="primary-btn" onClick={onUseCodex}>Use in chat →</button><button className="secondary-btn" disabled={busy} onClick={() => action("reconnect")}>Reconnect</button><button className="secondary-btn" disabled={busy || !!connection.active_turns} onClick={() => action("logout")}>Sign out / switch account</button></div>
        </> : <>
          <div className="button-row"><button className="primary-btn" disabled={busy || !connection?.installed || !!login} onClick={() => action("login", { method: "browser" })}>{busy ? "Connecting…" : "Sign in with ChatGPT"}</button><button className="secondary-btn" disabled={busy || !connection?.installed || !!login} onClick={() => action("login", { method: "device" })}>Use a device code</button><button className="secondary-btn" disabled={busy} onClick={refresh}>Refresh status</button></div>
        </>}
        {connection && !connection.installed && <div className="notice">Codex runtime missing. Run <code>npm install</code> in frontend, then refresh.</div>}
        {login && <div className="login-panel" role="status"><strong>Finish sign-in</strong><p>{login.userCode ? "Enter this code on the verification page:" : "Continue in your browser."}</p>
          {login.userCode && <button className="device-code" onClick={async () => { try { await navigator.clipboard.writeText(login.userCode); setCopied(true); } catch { setError("Copy the code shown here manually."); } }}>{login.userCode} <small>{copied ? "Copied" : "Copy"}</small></button>}
          <div className="button-row"><button className="secondary-btn" onClick={() => openExternal(login.authUrl || login.verificationUrl).catch(e => setError(e.message))}>Open sign-in page ↗</button><button className="secondary-btn" disabled={busy} onClick={() => action("login/cancel")}>Cancel sign-in</button></div>
        </div>}
        {(error || connection?.message) && <div className="error-banner" role="alert">{error || connection.message}</div>}
      </section>
      {signedIn && <section className="connection-card"><div className="section-heading"><h2>Subscription usage</h2><button className="secondary-btn" onClick={loadUsage}>Refresh</button></div>
        {Object.entries(buckets).map(([key, bucket]) => <div key={key} className="usage-bucket"><h3>{bucket.limitName || "Codex"}</h3>{["primary", "secondary"].filter(k => bucket[k]).map((name, index) => {
          const quota = bucket[name]; const percent = Math.min(100, Math.max(0, quota.usedPercent || 0));
          return <div key={name} className="usage-window"><div><span>{index === 0 ? "Current window" : "Extended window"}</span><strong>{Math.round(percent)}% used</strong></div><progress max="100" value={percent} /><small>{quota.resetsAt ? `Resets ${new Date(quota.resetsAt * 1000).toLocaleString()}` : "Reset time unavailable"}</small></div>;
        })}</div>)}
        {!Object.keys(buckets).length && <p>{usageError || "Usage details are not available yet."}</p>}
        {usageError && Object.keys(buckets).length > 0 && <div className="notice">{usageError}</div>}
      </section>}
      <ClaudeConnection connection={claudeConnection} refresh={refreshClaude} onUse={onUseClaude} />
      <MuseConnection connection={museConnection} refresh={refreshMuse} onUse={onUseMuse} />
      <KimiConnection connection={kimiConnection} refresh={refreshKimi} onUse={onUseKimi} />
      <section className="connection-card"><div className="connection-card-top"><div className="provider-mark">Q</div><div><h2>Qwen Code</h2></div></div><p>Sign-in unavailable. Use a Qwen API model instead.</p><button className="secondary-btn" onClick={onOpenModels}>Manage models →</button></section>
      <section className="connection-card"><div className="connection-card-top"><div className="provider-mark muted">⌘</div><div><h2>API providers</h2></div><span className="pill">Optional</span></div><p>Provider billing may apply.</p><button className="secondary-btn" onClick={onOpenModels}>Manage models →</button></section>
    </div>
  </div>;
}
