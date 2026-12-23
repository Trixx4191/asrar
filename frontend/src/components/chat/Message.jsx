import { memo, useEffect, useState } from "react";
import Icon from "../Icon";
import Disclosure from "../ui/Disclosure";
import { Button, Spinner, Tile } from "../ui/Controls";
import Markdown from "./Markdown";
import ArtifactCard from "./ArtifactCard";
import { blockArtifacts, fileArtifacts } from "./artifacts";
import { modelBrand, providerName } from "../../brands";
import { BrandMark } from "../ui/Brand";
import DiffView, { diffFiles } from "./DiffView";
import { screenshotPaths, toolArgument, toolInfo, toolSummary } from "./tools";
import { api, apiFetch, API } from "../../api";
import { permissionMode } from "../../permissions";

const compact = value => {
  const number = Number(value || 0);
  if (number >= 1e6) return `${(number / 1e6).toFixed(1)}M`;
  if (number >= 1e4) return `${Math.round(number / 1e3)}k`;
  if (number >= 1e3) return `${(number / 1e3).toFixed(1)}k`;
  return String(number);
};
const full = value => Number(value || 0).toLocaleString();

// "…\n\nAttached files:\n- /path/a\n- /path/b" → the text and the file names.
const ATTACHED = "\n\nAttached files:\n";
function splitAttachments(content) {
  const at = (content || "").lastIndexOf(ATTACHED);
  if (at < 0) return { text: content, files: [] };
  const files = content.slice(at + ATTACHED.length).split("\n").map(line => line.replace(/^- /, "").trim()).filter(Boolean);
  return { text: content.slice(0, at), files };
}

// A thumbnail of an image the user sent; a plain chip if it can't be loaded.
function SentImage({ path }) {
  const [src, setSrc] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let url = null;
    let live = true;
    apiFetch(`/uploads/preview?path=${encodeURIComponent(path)}`)
      .then(response => { if (!response.ok) throw new Error(); return response.blob(); })
      .then(blob => { url = URL.createObjectURL(blob); if (live) setSrc(url); else URL.revokeObjectURL(url); })
      .catch(() => live && setFailed(true));
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [path]);
  const name = path.split(/[\\/]/).pop();
  if (failed) return <span className="sent-file" title={path}><Icon name="photo" />{name}</span>;
  return <span className="sent-image" title={name}>{src ? <img src={src} alt={name} /> : <Spinner label="Loading image" />}</span>;
}

export function UserMessage({ msg, fresh, onEdit }) {
  const [copied, setCopied] = useState(false);
  if (msg.resume) {
    return (
      <div className={`msg msg-user${fresh ? " fresh" : ""}`}>
        <div className="resume-chip"><Icon name="arrow_clockwise" /><span>Continued the unfinished task</span></div>
      </div>
    );
  }
  if (msg.steer) {
    return (
      <div className={`msg msg-user${fresh ? " fresh" : ""}`}>
        <div className="note-chip"><Icon name="arrow_turn_down_right" /><span>Note sent while working: {msg.content}</span></div>
      </div>
    );
  }
  const { text, files } = splitAttachments(msg.content);
  async function copy() {
    try { await navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1800); }
    catch { setCopied(false); }
  }
  return (
    <div className={`msg msg-user${fresh ? " fresh" : ""}`}>
      {files.length > 0 && (
        <div className="sent-files">
          {files.map(path => (
            /\.(png|jpe?g|gif|webp)$/i.test(path)
              ? <SentImage key={path} path={path} />
              : <span key={path} className="sent-file" title={path}><Icon name="doc" />{path.split(/[\\/]/).pop()}</span>
          ))}
        </div>
      )}
      {!!text && <div className="bubble">{text}</div>}
      <div className="user-actions">
        {msg.time && <span className="msg-time">{msg.time}</span>}
        <button type="button" className="icon-btn sm" aria-label={copied ? "Copied" : "Copy message"} title={copied ? "Copied" : "Copy"} onClick={copy}>
          <Icon name={copied ? "checkmark" : "doc_on_doc"} />
        </button>
        {onEdit && <button type="button" className="icon-btn sm" aria-label="Edit and resend" title="Edit and resend" onClick={() => onEdit(msg.content)}>
          <Icon name="pencil" />
        </button>}
      </div>
    </div>
  );
}

// The working model's logo, breathing; a dot until the model is known.
function LiveMark({ model, label }) {
  const brand = model ? modelBrand(model) : null;
  return (
    <span className="live-mark" role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : "true"}>
      {brand ? <BrandMark brand={brand} /> : <i className="live-dot" />}
    </span>
  );
}

function Thinking({ text, active, model }) {
  return (
    <Disclosure className="thinking" head={<>
      {active ? <LiveMark model={model} /> : <Icon name="lightbulb" className="lead" />}
      <span className={`label${active ? " shimmer" : ""}`}>{active ? "Thinking…" : "Thought process"}</span>
    </>}>
      <div className="thought selectable">{text}</div>
    </Disclosure>
  );
}

// running while the turn streams and no result has come back; stopped if the
// turn ended first.
function callState(call, live) {
  if (call.success === false) return "failed";
  if (call.success === true || (call.result !== undefined && call.result !== null && call.result !== "")) return "done";
  return live ? "running" : "stopped";
}

function ToolStep({ call, live }) {
  const [open, setOpen] = useState(false);
  const info = toolInfo(call.name);
  const state = callState(call, live);
  const argument = toolArgument(call.args, call.name);
  const summary = state === "running" ? "" : toolSummary(call.name, call.result, call.success);
  const hasOutput = state !== "running" && typeof call.result === "string" && call.result.trim();
  const body = <>
    <Icon name={info.icon.replace(/_fill$/, "")} className="step-icon" />
    <span className="what">{state === "running" ? info.doing : info.done}</span>
    <span className="arg" title={argument}>{argument}</span>
    {summary && <span className={`res${state === "failed" ? " bad" : ""}`}>{summary}</span>}
    {state === "running" ? <Spinner className="st" label="Running" />
      : state === "failed" ? <Icon name="xmark" className="st bad" label="Failed" />
        : state === "stopped" ? <Icon name="minus" className="st muted" label="Stopped" />
          : <Icon name="checkmark" className="st done" label="Done" />}
  </>;
  if (!hasOutput) return <div className="step">{body}</div>;
  return <>
    <button type="button" className="step" aria-expanded={open} onClick={() => setOpen(value => !value)}>{body}</button>
    <div className={`step-out${open ? " open" : ""}`} inert={open ? undefined : ""}>
      <div><pre className="tool-out selectable">{call.result}</pre></div>
    </div>
  </>;
}

function Activity({ calls, live, model }) {
  const failed = calls.filter(call => call.success === false).length;
  const current = live ? [...calls].reverse().find(call => callState(call, live) === "running") : null;
  const currentInfo = current ? toolInfo(current.name) : null;
  const label = current
    ? `${currentInfo.doing}…`
    : live ? "Working…" : failed ? `Finished with ${failed} failed step${failed === 1 ? "" : "s"}` : "Finished";
  return (
    <Disclosure className="activity" defaultOpen={live} head={<>
      {live ? <LiveMark model={model} label="Working" /> : failed
        ? <Icon name="exclamationmark_circle" className="st muted" />
        : <Icon name="checkmark" className="st done" />}
      <span className={`label${live ? " shimmer" : ""}`}>{label}</span>
      <span className="count">{calls.length} step{calls.length === 1 ? "" : "s"}</span>
    </>}>
      {calls.map((call, index) => <ToolStep key={call.id || index} call={call} live={live} />)}
    </Disclosure>
  );
}

// Screenshots the agent's browser took during this turn.
function Screenshot({ path }) {
  const [src, setSrc] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    api(`/browser/screenshot?path=${encodeURIComponent(path)}`)
      .then(data => live && setSrc(data.data_url)).catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [path]);
  if (failed) return null;
  return (
    <figure className="browser-shot">
      {src ? <img src={src} alt="Browser screenshot" loading="lazy" />
        : <div className="browser-shot-wait"><Spinner label="Loading screenshot" /></div>}
    </figure>
  );
}

function Screenshots({ calls }) {
  const paths = screenshotPaths(calls);
  if (!paths.length) return null;
  return <div className="browser-shots">{paths.map(path => <Screenshot key={path} path={path} />)}</div>;
}

function FileChange({ file, defaultOpen }) {
  const [open, setOpen] = useState(defaultOpen);
  return <>
    <button type="button" className="step" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <Icon name="pencil" className="step-icon" />
      <span className="arg file" title={file.path}>{file.path}</span>
      <span className="res"><span className="plus">+{file.added}</span> <span className="minus">−{file.removed}</span></span>
      <Icon name="chevron_right" className={`row-chev${open ? " open" : ""}`} />
    </button>
    <div className={`step-out${open ? " open" : ""}`} inert={open ? undefined : ""}>
      <div><DiffView text={file.diff} /></div>
    </div>
  </>;
}

function attachmentSize(n) {
  if (n == null) return "";
  const units = ["B", "KB", "MB", "GB"];
  let value = n, i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i += 1; }
  return i === 0 ? `${value} B` : `${value.toFixed(1)} ${units[i]}`;
}

// Files Asrār sent the user: a download card per file (zips get a box icon).
function Attachments({ items }) {
  return (
    <div className="attachments">
      {items.map(file => {
        const zip = /\.zip$/i.test(file.name || "");
        return (
          <a key={file.id} className="attachment" href={`${API}${file.url}`} download={file.name}
            target="_blank" rel="noreferrer">
            <Tile icon={zip ? "archivebox" : "doc"} />
            <span className="attachment-info">
              <span className="attachment-name" title={file.name}>{file.name}</span>
              <span className="attachment-size">{attachmentSize(file.size)}</span>
            </span>
            <Icon name="arrow_down_circle" className="attachment-dl" />
          </a>
        );
      })}
    </div>
  );
}

function Changes({ diffs }) {
  const files = diffFiles(diffs);
  if (!files.length) return null;
  const added = files.reduce((sum, file) => sum + file.added, 0);
  const removed = files.reduce((sum, file) => sum + file.removed, 0);
  const name = files.length === 1 ? files[0].path.split(/[\\/]/).pop() : null;
  return (
    <Disclosure className="changes" defaultOpen head={<>
      <Icon name="doc_on_doc" className="lead-quiet" />
      <span className="label">{name ? `Changed ${name}` : `Changed ${files.length} files`}</span>
      <span className="count"><span className="plus">+{added}</span> <span className="minus">−{removed}</span></span>
    </>}>
      {files.map((file, index) => <FileChange key={`${file.path}-${index}`} file={file} defaultOpen={files.length === 1} />)}
    </Disclosure>
  );
}

function Details({ msg }) {
  const rows = [];
  const usage = msg.usage || {};
  if (msg.model?.display_name) rows.push(["Model", msg.model.display_name + (msg.model.provider && msg.model.provider !== "auto" ? ` · ${providerName(msg.model.provider)}` : "")]);
  if (msg.taskType) {
    const source = { keyword: "keywords", model: "model", hybrid: "hybrid" }[msg.classificationSource];
    rows.push(["Task", `${msg.taskType}${source ? ` · ${source}` : ""}${typeof msg.confidence === "number" ? ` ${Math.round(msg.confidence * 100)}%` : ""}`]);
  }
  if (msg.sticky) rows.push(["Routing", "Kept the previous model for a follow-up"]);
  if (msg.routingReason) rows.push(["Why this model", msg.routingReason]);
  if (!msg.planMode && msg.permissionMode) rows.push(["Permissions", permissionMode(msg.permissionMode).label]);
  if (msg.skillsLoaded?.length) rows.push(["Skills", msg.skillsLoaded.join(", ")]);
  if (msg.timings?.routing_ms != null) rows.push(["Routing time", `${Math.round(msg.timings.routing_ms)} ms`]);
  if (msg.timings?.time_to_first_token_ms != null) rows.push(["First token", `${(msg.timings.time_to_first_token_ms / 1000).toFixed(2)} s`]);
  if (Number.isFinite(usage.model_requests)) rows.push(["Model requests", String(usage.model_requests)]);
  if (usage.reported_usage_requests > 0) {
    rows.push(["Tokens", `${full(usage.input_tokens)} in · ${full(usage.output_tokens)} out`]);
    if (usage.cache_read_tokens > 0) rows.push(["From cache", `${full(usage.cache_read_tokens)} tokens`]);
  } else if (usage.estimated_input_tokens) rows.push(["Tokens", `About ${full(usage.estimated_input_tokens)} in (estimated)`]);
  if (usage.context_chars_saved > 0) rows.push(["Context saved", `${full(usage.context_chars_saved)} characters`]);
  if (usage.total?.totalTokens != null) rows.push(["This thread", `${full(usage.total.totalTokens)} tokens`]);
  if (!rows.length) return null;
  return <dl className="details selectable">{rows.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>;
}

function usageLine(usage) {
  if (!usage) return "";
  if (usage.reported_usage_requests > 0) return `${compact(usage.input_tokens)} in · ${compact(usage.output_tokens)} out`;
  if (usage.estimated_input_tokens) return `~${compact(usage.estimated_input_tokens)} in`;
  if (usage.total?.totalTokens != null) return `${compact(usage.total.totalTokens)} tokens`;
  return "";
}

const NOTE_STATES = {
  queued: { icon: "clock", label: "Note queued" },
  delivered: { icon: "checkmark_alt", label: "Note delivered" },
  unsent: { icon: "exclamationmark_circle", label: "Not delivered" },
};

// A title for a reply opened as a document: its first heading or first line.
function replyTitle(text) {
  const heading = text.match(/^\s*#{1,3}\s+(.{1,90})$/m)?.[1];
  const first = (heading || text.trim().split("\n")[0] || "Reply").replace(/[*_`#>]/g, "").trim();
  return first.length > 70 ? `${first.slice(0, 67)}…` : first || "Reply";
}

export const AssistantMessage = memo(function AssistantMessage({ msg, agentName, showActivity = true, fresh, onRestore, restoreDisabled = false, onImplementPlan, onRetry, onOpenArtifact, activeArtifact }) {
  const [copied, setCopied] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const streaming = !!msg.streaming;
  const hasTools = showActivity && msg.toolCalls?.length > 0;
  const waitingForText = streaming && !msg.content && !msg.nudging && !(showActivity && (msg.reasoning || msg.toolCalls?.length));
  const usage = showActivity ? usageLine(msg.usage) : "";
  const shownBlocks = new Set(blockArtifacts(msg.content).map(item => item.content.trim()));
  const fileDocs = showActivity ? fileArtifacts(msg.toolCalls).filter(item => !shownBlocks.has(item.content.trim())) : [];
  const canOpenAsDoc = !!onOpenArtifact && !streaming && (msg.content || "").length > 600 && !blockArtifacts(msg.content).length;
  const hasDetails = showActivity && (msg.model || msg.taskType || msg.routingReason || msg.timings || msg.usage || msg.skillsLoaded?.length);
  async function copy() {
    try { await navigator.clipboard.writeText(msg.content); setCopied(true); setTimeout(() => setCopied(false), 1800); }
    catch { setCopied(false); }
  }
  return <>
    <div className={`msg msg-assistant${fresh ? " fresh" : ""}`} aria-busy={streaming || undefined}>
      {msg.planMode && <div className="mode-chip"><Icon name="list_bullet_below_rectangle" />Plan mode · nothing will be changed</div>}
      {showActivity && msg.reasoning && <Thinking text={msg.reasoning} model={msg.model} active={streaming && !msg.content && !msg.toolCalls?.length} />}
      {hasTools && <Activity calls={msg.toolCalls} live={streaming} model={msg.model} />}
      {hasTools && <Screenshots calls={msg.toolCalls} />}
      {fileDocs.length > 0 && (
        <div className="artifact-list">
          {fileDocs.map(item => <ArtifactCard key={item.id} artifact={item} onOpen={onOpenArtifact}
            active={!!activeArtifact && activeArtifact.id === item.id && activeArtifact.content === item.content} />)}
        </div>
      )}
      {msg.steers?.length > 0 && (
        <div className="notes">
          {msg.steers.map((note, index) => {
            const state = NOTE_STATES[note.status] || NOTE_STATES.queued;
            return <div key={index} className={`note-chip ${note.status}`}><Icon name={state.icon} /><span><b>{state.label}:</b> {note.text}</span></div>;
          })}
        </div>
      )}
      {msg.diffs?.length > 0 && <Changes diffs={msg.diffs} />}
      {msg.nudging && (
        <div className="nudge"><Spinner label="Checking" />
          <span>Double-checking {msg.nudgeFiles?.length ? msg.nudgeFiles.join(", ") : "the changes"} before finishing…</span>
        </div>
      )}
      {waitingForText && <div className="typing" role="status"><LiveMark model={msg.model} /><span className="shimmer">Thinking…</span></div>}
      {!!msg.content && <Markdown text={msg.content} className={streaming ? "streaming" : ""} streaming={streaming}
        onOpenArtifact={onOpenArtifact} activeArtifact={activeArtifact} />}
      {msg.attachments?.length > 0 && <Attachments items={msg.attachments} />}
      {msg.notice && <div className="banner info msg-notice" role="status"><Icon name="info_circle_fill" /><span className="banner-text">{msg.notice}</span></div>}
      {onImplementPlan && msg.planMode && !streaming && msg.content && (
        <div className="plan-actions">
          <Button icon="hammer_fill" onClick={onImplementPlan}>Implement this plan</Button>
          <span>Turns plan mode off and asks {agentName} to carry it out.</span>
        </div>
      )}
      {!streaming && (msg.content || hasDetails) && (
        <div className="msg-actions">
          {!!msg.content && <button type="button" className="icon-btn sm" aria-label={copied ? "Copied" : "Copy message"} title={copied ? "Copied" : "Copy"} onClick={copy}>
            <Icon name={copied ? "checkmark" : "doc_on_doc"} />
          </button>}
          {canOpenAsDoc && <button type="button" className="icon-btn sm" aria-label="Open as document" title="Open in the side panel to edit and export"
            onClick={() => onOpenArtifact({ id: `reply-${msg.id ?? msg.time}`, kind: "markdown", content: msg.content, title: replyTitle(msg.content) })}>
            <Icon name="sidebar_right" />
          </button>}
          {onRetry && <button type="button" className="icon-btn sm" aria-label="Retry" title="Ask again" onClick={onRetry}>
            <Icon name="arrow_clockwise" />
          </button>}
          {hasDetails && <button type="button" className="icon-btn sm" aria-expanded={detailsOpen} aria-label="Details" title="Routing, timing and usage"
            onClick={() => setDetailsOpen(value => !value)}><Icon name="info_circle" /></button>}
          {usage && <span className="usage">{usage}</span>}
          {msg.model?.display_name && <span className="usage model-name" title={msg.model.display_name}>
            {modelBrand(msg.model) && <BrandMark brand={modelBrand(msg.model)} />}{msg.model.display_name}</span>}
          {msg.time && <span className="who-time">{msg.time}</span>}
        </div>
      )}
      {hasDetails && <div className={`step-out details-wrap${detailsOpen ? " open" : ""}`} inert={detailsOpen ? undefined : ""}><div><Details msg={msg} /></div></div>}
    </div>
    {msg.checkpoint && !streaming && onRestore && (
      <div className={`checkpoint${msg.checkpoint.restored ? " restored" : ""}`}>
        <span className="pill"><Icon name={msg.checkpoint.restored ? "arrow_uturn_left" : "clock"} />
          {msg.checkpoint.restored ? "Files were restored to before this turn" : "Checkpoint before this turn's changes"}</span>
        {!msg.checkpoint.restored && <button type="button" className="link-btn" disabled={restoreDisabled} onClick={() => onRestore(msg.checkpoint)}>
          <Icon name="arrow_uturn_left" />Restore
        </button>}
      </div>
    )}
  </>;
});
