import { memo, useState, useRef, useEffect, useCallback } from "react";
import { createPortal } from "react-dom";
import nalaynSymbol from "../assets/nalayn.png";
import ModelBadge from "./ModelBadge";
import Markdown from "./Markdown";
import { apiFetch as fetch, api, API } from "../api";
import { permissionMode } from "../permissions";

const ToolCall = memo(function ToolCall({ name, args, result, success }) {
  const [open, setOpen] = useState(false);
  const argStr = Object.entries(args || {})
    .map(([k, v]) => `${k}=${JSON.stringify(v).slice(0, 60)}`)
    .join(", ");

  let statusNode;
  if (result === undefined || result === null || result === "") {
    statusNode = <span className="tool-call-status running">⟳</span>;
  } else if (success === false) {
    statusNode = <span className="tool-call-status failed">✗</span>;
  } else {
    statusNode = <span className="tool-call-status done">✓</span>;
  }

  return (
    <div className="tool-call-block">
      <div className="tool-call-header" onClick={() => setOpen(o => !o)}>
        <span className="tool-call-icon">⚙</span>
        <span className="tool-call-name">{name}</span>
        {argStr && <span className="tool-call-args">({argStr})</span>}
        {statusNode}
        <span className="tool-call-toggle">{open ? "▲" : "▼"}</span>
      </div>
      {open && result && (
        <pre className="tool-call-result">{result}</pre>
      )}
    </div>
  );
});

function PlanPanel({ items }) {
  if (!items || items.length === 0) return null;
  const done = items.filter(it => it.status === "completed").length;
  const icon = { completed: "✓", in_progress: "→", pending: "○" };

  return (
    <div className="plan-panel">
      <div className="plan-panel-header">Plan · {done}/{items.length}</div>
      <div className="plan-panel-items">
        {items.map((it, i) => (
          <div key={i} className={`plan-item ${it.status}`}>
            <span className="plan-item-icon">{icon[it.status] || "○"}</span>
            <span className="plan-item-text">{it.content}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

const Message = memo(function Message({ msg, showActivity = true, onRestore, restoreDisabled = false, onImplementPlan }) {
  const [copied, setCopied] = useState(false);

  return (
    <div className={`message ${msg.role}`}>
      <div className="message-meta">
        {msg.role === "user" ? (msg.steer ? "you · note while working" : "you") : (
          <ModelBadge
            model={msg.model}
            taskType={msg.taskType}
            classificationSource={msg.classificationSource}
            confidence={msg.confidence}
            sticky={msg.sticky}
          />
        )}
        <span>{msg.time}</span>
        {!!msg.content && <button className="message-copy" onClick={async () => {
          try { await navigator.clipboard.writeText(msg.content); setCopied(true); setTimeout(() => setCopied(false), 1800); }
          catch { setCopied(false); }
        }}>{copied ? "Copied" : "Copy"}</button>}
      </div>
      {showActivity && msg.routingReason && (
        <div className="routing-reason" title={msg.routingReason}>
          {msg.routingReason}
        </div>
      )}
      {msg.planMode && <div className="mode-chip plan">Plan mode · nothing will be changed</div>}
      {showActivity && !msg.planMode && msg.permissionMode && <div className="routing-reason">{permissionMode(msg.permissionMode).label} permissions</div>}
      {showActivity && msg.skillsLoaded?.length > 0 && <div className="routing-reason">Skills: {msg.skillsLoaded.join(", ")}</div>}
      {showActivity && msg.timings && <div className="routing-reason">
        Routing {Math.round(msg.timings.routing_ms || 0)} ms
        {msg.timings.time_to_first_token_ms != null && ` · First token ${(msg.timings.time_to_first_token_ms / 1000).toFixed(2)} s`}
      </div>}

      {showActivity && Number.isFinite(msg.usage?.model_requests) && <div className="routing-reason" title={msg.usage.estimate_method}>
        {msg.usage.model_requests} model request{msg.usage.model_requests === 1 ? "" : "s"}
        {msg.usage.reported_usage_requests > 0
          ? ` · ${Number(msg.usage.input_tokens || 0).toLocaleString()} in / ${Number(msg.usage.output_tokens || 0).toLocaleString()} out tokens`
            + (msg.usage.cache_read_tokens > 0 ? ` (${Number(msg.usage.cache_read_tokens).toLocaleString()} from cache)` : "")
          : ` · Est. input ${Number(msg.usage.estimated_input_tokens || 0).toLocaleString()} tokens`}
        {msg.usage.context_chars_saved > 0 && ` · ${Number(msg.usage.context_chars_saved).toLocaleString()} context characters avoided`}
      </div>}

      {showActivity && msg.reasoning && <Thinking text={msg.reasoning} active={msg.streaming && !msg.content} />}

      {/* Tool call blocks — shown above the text */}
      {showActivity && msg.toolCalls?.length > 0 && (
        <div className="tool-calls-list">
          {msg.toolCalls.map((tc, i) => (
            <ToolCall key={i} name={tc.name} args={tc.args} result={tc.result} success={tc.success} />
          ))}
        </div>
      )}

      {msg.steers?.length > 0 && (
        <div className="steer-notes">
          {msg.steers.map((note, i) => (
            <div key={i} className={`steer-note ${note.status}`}>
              <span className="steer-note-label">{{ queued: "Note queued", delivered: "Note delivered", unsent: "Not delivered" }[note.status]}</span>
              <span className="steer-note-text">{note.text}</span>
            </div>
          ))}
        </div>
      )}

      {msg.diffs?.length > 0 && (
        <div className="diffs-list">
          {msg.diffs.map((d, i) => (
            <DiffBlock key={i} path={d.path} diff={d.diff} />
          ))}
        </div>
      )}

      {msg.checkpoint && !msg.streaming && onRestore && (
        <div className={`checkpoint-row ${msg.checkpoint.restored ? "restored" : ""}`}>
          <span>{msg.checkpoint.restored ? "Files were restored to before this turn" : "Files were snapshotted before this turn's changes"}</span>
          {!msg.checkpoint.restored && <button disabled={restoreDisabled} onClick={() => onRestore(msg.checkpoint)}>Restore files</button>}
        </div>
      )}

      {msg.nudging && (
        <div className="nudge-banner">
          <span className="nudge-icon">⟳</span>
          <span>
            Double-checking {msg.nudgeFiles?.length ? msg.nudgeFiles.join(", ") : "the changes"} before finishing…
          </span>
        </div>
      )}

      <div className="message-bubble">
        {msg.role === "user" ? <span style={{ whiteSpace: "pre-wrap" }}>{msg.content}</span> : <Markdown text={msg.content} />}
        {msg.streaming && <span className="stream-cursor">▋</span>}
      </div>
      {msg.notice && <div className="notice" role="status">{msg.notice}</div>}
      {onImplementPlan && msg.planMode && !msg.streaming && msg.content && (
        <div className="plan-actions">
          <button className="primary-btn" onClick={onImplementPlan}>Implement this plan</button>
          <span>Turns plan mode off and asks the agent to carry it out.</span>
        </div>
      )}
      {msg.usage?.total?.totalTokens != null && showActivity && <div className="routing-reason">{msg.usage.total.totalTokens.toLocaleString()} tokens in this thread</div>}
    </div>
  );
});

function timeLabel(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

function relativeLabel(iso) {
  if (!iso) return "";
  const diffMs = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return "now";
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h`;
  return `${Math.floor(hrs / 24)}d`;
}

function DiffBlock({ path, diff }) {
  const [open, setOpen] = useState(true);
  const lines = (diff || "").split("\n");

  return (
    <div className="diff-block">
      <div className="diff-block-header" onClick={() => setOpen(o => !o)}>
        <span className="diff-block-icon">±</span>
        <span className="diff-block-path">{path}</span>
        <span className="diff-block-toggle">{open ? "▲" : "▼"}</span>
      </div>
      {open && (
        <pre className="diff-block-body">
          {lines.map((line, i) => {
            let cls = "diff-ctx";
            if (line.startsWith("+") && !line.startsWith("+++")) cls = "diff-add";
            else if (line.startsWith("-") && !line.startsWith("---")) cls = "diff-del";
            else if (line.startsWith("@@")) cls = "diff-hunk";
            return <div key={i} className={cls}>{line || " "}</div>;
          })}
        </pre>
      )}
    </div>
  );
}

function QuestionBanner({ pending, onAnswer, busy }) {
  const [answers, setAnswers] = useState({});
  const formRef = useRef(null);
  useEffect(() => {
    const previous = document.activeElement;
    formRef.current?.querySelector("input, button")?.focus();
    return () => { if (previous?.isConnected) previous.focus(); };
  }, [pending.action_id]);
  return createPortal(
    <form ref={formRef} className="approval-banner approval-popup question-popup" role="dialog" aria-labelledby="question-title" aria-busy={busy} onSubmit={e => { e.preventDefault(); if (!busy) onAnswer(answers); }}>
      <div className="approval-banner-text"><strong id="question-title">Your input is needed</strong></div>
      <div className="approval-popup-details">
        {(pending.questions || []).map(question => <div key={question.id} className="question-field">
          <label className="field-label">{question.question}
            <input type={question.isSecret ? "password" : "text"} required disabled={busy} maxLength={4000} autoComplete="off" placeholder="Type your answer…" value={answers[question.id] || ""} onChange={e => setAnswers(previous => ({ ...previous, [question.id]: e.target.value }))} />
          </label>
          {question.options?.length > 0 && <div className="question-options">{question.options.map(option => <button type="button" disabled={busy} key={option.label} aria-pressed={answers[question.id] === option.label} className={`approval-popup-button ${answers[question.id] === option.label ? "selected" : ""}`} title={option.description} onClick={() => setAnswers(previous => ({ ...previous, [question.id]: option.label }))}>{option.label}{option.description && <small>{option.description}</small>}</button>)}</div>}
        </div>)}
      </div>
      <div className="approval-banner-actions"><button type="submit" className="approval-popup-button approval-popup-confirm" disabled={busy}>{busy ? "Submitting…" : "Continue"}</button></div>
    </form>,
    document.body
  );
}

// Show what an approval would actually do: the command, code, patch or new file
// content, rather than the raw JSON arguments.
function approvalPreview(detail) {
  let args;
  try { args = JSON.parse(detail); } catch { return detail; } // clipped JSON: show it as is
  if (!args || typeof args !== "object") return detail;
  if (typeof args.command === "string") return args.command;
  if (typeof args.code === "string") return args.code;
  if (typeof args.patch === "string") return args.patch;
  const edits = Array.isArray(args.edits) ? args.edits : args.old_string !== undefined ? [args] : null;
  if (args.path && edits) return [args.path, ...edits.map(edit => `- ${edit.old_string ?? ""}\n+ ${edit.new_string ?? ""}`)].join("\n\n");
  if (args.path && typeof args.content === "string") return `${args.path}\n\n${args.content}`;
  return detail;
}

function ApprovalBanner({ pending, onAnswer, busy }) {
  const sheetRef = useRef(null);
  const options = pending.questions?.[0]?.options?.length
    ? pending.questions[0].options
    : [{ label: "Allow once" }, { label: "Allow for this chat" }, { label: "Deny" }];
  const deny = options.find(option => /deny/i.test(option.label)) || options[options.length - 1];
  useEffect(() => {
    const previous = document.activeElement;
    // Focus the sheet, not a button, so an Enter meant for the composer cannot approve anything.
    sheetRef.current?.focus();
    return () => { if (previous?.isConnected) previous.focus(); };
  }, [pending.action_id]);
  const preview = pending.detail ? approvalPreview(pending.detail) : "";
  return createPortal(
    <div ref={sheetRef} tabIndex={-1} className="approval-banner approval-popup approval-sheet" role="alertdialog"
      aria-labelledby="approval-title" aria-describedby="approval-summary" aria-busy={busy}
      onKeyDown={e => { if (e.key === "Escape" && !busy) { e.preventDefault(); onAnswer({ decision: deny.label }); } }}>
      <div className="approval-banner-text"><strong id="approval-title">Allow this action?</strong></div>
      <p id="approval-summary" className="approval-summary">{pending.summary || pending.tool}</p>
      {preview && <pre className="approval-banner-command">{preview}</pre>}
      <p className="approval-reason">{pending.tool}{pending.reason ? ` · ${permissionMode(pending.reason).label} mode` : ""} · Esc denies</p>
      <div className="approval-banner-actions">
        {options.map(option => (
          <button key={option.label} type="button" disabled={busy} title={option.description}
            className={`approval-popup-button ${option === deny ? "approval-deny-option" : option === options[0] ? "approval-popup-confirm" : ""}`}
            onClick={() => onAnswer({ decision: option.label })}>{option.label}</button>
        ))}
      </div>
    </div>,
    document.body
  );
}

function Thinking({ text, active }) {
  return (
    <details className="thinking-block">
      <summary>{active ? "Thinking…" : "Thought process"}</summary>
      <div className="thinking-text">{text}</div>
    </details>
  );
}

function restoreSummary(result) {
  const reverted = result?.reverted?.length || 0;
  const removed = result?.removed?.length || 0;
  if (!reverted && !removed) return "Files already matched the snapshot; nothing changed.";
  const parts = [];
  if (reverted) parts.push(`${reverted} file${reverted === 1 ? "" : "s"} put back`);
  if (removed) parts.push(`${removed} new file${removed === 1 ? "" : "s"} removed`);
  return `Restored: ${parts.join(", ")}.`;
}

// Normalize a tool_calls entry from the DB (key "tool") into the shape
// the Message/ToolCall components expect (key "name").
function normalizeToolCalls(raw) {
  return (raw || []).map(tc => ({
    name: tc.name || tc.tool,
    args: tc.args || {},
    result: tc.result || "",
    success: tc.success,
  }));
}

export default function Chat({ forceModel, models = [], onForceModelChange, onModelsChanged, preferences, connection, onConnect, onBusyChange }) {
  const [messages, setMessages]   = useState([]);
  const [input, setInput]         = useState("");
  const [loading, setLoading]     = useState(false);
  const [conversations, setConversations] = useState([]);
  const [conversationId, setConversationId] = useState(null);
  const [plan, setPlan]           = useState([]); // current step-by-step plan (update_plan tool)
  const [pendingApprovals, setPendingApprovals] = useState([]);
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [contextFiles, setContextFiles] = useState([]);
  const [contextPath, setContextPath] = useState("");
  const [showContextInput, setShowContextInput] = useState(false);
  const [awayFromBottom, setAwayFromBottom] = useState(false);
  const [planMode, setPlanMode] = useState(false);       // API runtime: plan without changing anything
  const [hasCheckpoints, setHasCheckpoints] = useState(false);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [lastRestore, setLastRestore] = useState(null); // { checkpointId, undoCheckpoint } for "Undo restore"
  const stickToBottom = useRef(true);
  const [search, setSearch] = useState("");
  const chatsMenuRef = useRef(null);
  function closeChatsMenu() {
    if (chatsMenuRef.current) chatsMenuRef.current.open = false;
  }
  useEffect(() => {
    function dismiss(event) {
      if (!chatsMenuRef.current?.contains(event.target)) closeChatsMenu();
    }
    function escape(event) {
      if (event.key === "Escape" && chatsMenuRef.current?.open) {
        closeChatsMenu();
        chatsMenuRef.current.querySelector("summary")?.focus();
      }
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, []);
  const [chatRuntime, setChatRuntime] = useState(null);
  const [lastPrompt, setLastPrompt] = useState("");
  const [statusError, setStatusError] = useState("");
  const runtime = preferences?.runtime || "codex";
  const runtimeMismatch = !!chatRuntime && runtime !== chatRuntime;
  const turnRuntime = useRef(runtime);
  const bottomRef     = useRef(null);
  const abortRef      = useRef(null);
  const assistantRef  = useRef(null); // tracks the index of the current streaming message
  const conversationIdRef = useRef(null); // mirrors conversationId for use inside the stream loop

  useEffect(() => {
    if (stickToBottom.current) bottomRef.current?.scrollIntoView({ behavior: "auto" });
  }, [messages]);

  useEffect(() => {
    fetchConversations();
    return () => { abortRef.current?.abort(); };
  }, []);
  useEffect(() => { onBusyChange?.(loading); }, [loading, onBusyChange]);
  useEffect(() => {
    function shortcuts(e) {
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "o") { e.preventDefault(); newChat(); }
    }
    window.addEventListener("keydown", shortcuts);
    return () => window.removeEventListener("keydown", shortcuts);
  }, [loading]);

  const now = () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  async function fetchConversations() {
    try {
      const r = await fetch(`${API}/conversations`);
      const d = await r.json();
      setConversations(d.conversations || []);
    } catch {
      // Backend may be offline — leave the rail empty rather than erroring loudly.
    }
  }

  async function loadConversation(id) {
    if (loading) return;
    try {
      const r = await fetch(`${API}/conversations/${id}`);
      if (!r.ok) return;
      const d = await r.json();
      const conv = d.conversation;
      setChatRuntime(conv.runtime || "api");
      stickToBottom.current = true;
      setContextFiles([]);
      setPendingApprovals([]);
      setStatusError("");
      setNotice("");
      setLastRestore(null);
    setLastRestore(null);
      const mapped = (conv.messages || []).map(m => ({
        id: m.id,
        role: m.role,
        content: m.content,
        time: timeLabel(m.created_at),
        model: m.model || null,
        taskType: m.task_type || null,
        steer: m.role === "user" && m.task_type === "steer",
        toolCalls: normalizeToolCalls(m.tool_calls),
      }));
      setConversationId(id);
      conversationIdRef.current = id;
      setMessages(mapped);
      setPlan(conv.plan || []);
      setHasCheckpoints(false);
      if ((conv.runtime || "api") === "api") loadConversationExtras(id);
    } catch {
      // ignore — conversation may have been deleted concurrently
    }
  }

  // Checkpoints (for the Restore buttons) and approvals still waiting in this chat.
  async function loadConversationExtras(id) {
    const [checkpointData, pendingData] = await Promise.all([
      api(`/conversations/${id}/checkpoints`).catch(() => ({})),
      api(`/connections/api/pending?conversation_id=${encodeURIComponent(id)}`).catch(() => ({})),
    ]);
    if (conversationIdRef.current !== id) return;
    const list = (checkpointData.checkpoints || []).filter(item => item.user_message_id != null);
    if (list.length) {
      setMessages(previous => {
        const next = [...previous];
        for (const item of list) {
          const userIndex = next.findIndex(m => m.role === "user" && m.id === item.user_message_id);
          if (userIndex < 0) continue;
          const answerIndex = next.findIndex((m, index) => index > userIndex && m.role === "assistant");
          if (answerIndex < 0 || next[answerIndex].checkpoint) continue;
          next[answerIndex] = { ...next[answerIndex], checkpoint: { id: item.id, label: item.label, restored: !!item.restored_at } };
        }
        return next;
      });
    }
    setHasCheckpoints(list.some(item => !item.restored_at));
    const waiting = pendingData.pending || [];
    if (waiting.length) setPendingApprovals(waiting.map(event => ({ ...event, runtime: "api" })));
  }

  function newChat() {
    if (loading) return;
    setConversationId(null);
    conversationIdRef.current = null;
    setMessages([]);
    setPlan([]);
    setChatRuntime(null);
    setPendingApprovals([]);
    setStatusError("");
    setNotice("");
    setLastRestore(null);
    setHasCheckpoints(false);
    setInput("");
    setContextFiles([]);
    stickToBottom.current = true;
  }

  async function deleteConversation(id, e) {
    e.stopPropagation();
    if (!confirm("Delete this conversation? This can't be undone.")) return;
    await fetch(`${API}/conversations/${id}`, { method: "DELETE" });
    if (id === conversationId) newChat();
    fetchConversations();
  }

  // Update a specific field on the current assistant message
  function updateAssistant(updater) {
    setMessages(prev => prev.map((m, i) =>
      i === assistantRef.current ? updater(m) : m
    ));
  }

  // While an API task runs, a message becomes a note the agent reads at its next step.
  async function steer() {
    const text = input.trim();
    const cid = conversationIdRef.current;
    if (!text || turnRuntime.current !== "api" || !cid) return;
    setInput("");
    updateAssistant(m => ({ ...m, steers: [...(m.steers || []), { text, status: "queued" }] }));
    try {
      await api("/chat/steer", { method: "POST", body: { conversation_id: cid, message: text } });
    } catch (e) {
      updateAssistant(m => ({
        ...m,
        steers: (m.steers || []).filter(note => !(note.text === text && note.status === "queued")),
        notice: `Your note was not sent: ${e.message}`,
      }));
      setInput(previous => previous || text);
    }
  }

  async function send(overrideText, overrides = {}) {
    if (loading) { if (typeof overrideText !== "string") await steer(); return; }
    const typed = typeof overrideText !== "string";
    const text = (typed ? input : overrideText).trim();
    if (!text || !preferences || runtimeMismatch) return;
    if (runtime !== "api" && !connection?.connected) { onConnect?.(); return; }
    const usePlanMode = runtime === "api" && (overrides.planMode ?? planMode);
    setLastPrompt(text);
    setStatusError("");
    setNotice("");
    setLastRestore(null);
    turnRuntime.current = runtime;
    stickToBottom.current = true;
    const attached = runtime !== "api" ? contextFiles : [];

    setPendingApprovals([]);

    const userMsg = { role: "user", content: text + (attached.length ? "\n\nContext: " + attached.join(", ") : ""), time: now() };

    setMessages(prev => {
      const next = [...prev, userMsg];
      assistantRef.current = next.length; // placeholder will be at this index
      return next;
    });

    if (typed) setInput("");
    setLoading(true);

    // Add streaming placeholder
    setMessages(prev => [...prev, {
      role: "assistant",
      content: "",
      streaming: true,
      model: null,
      taskType: null,
      toolCalls: [],
      time: now(),
    }]);

    try {
      const controller = new AbortController();
      abortRef.current = controller;

      const res = await fetch(`${API}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          conversation_id: conversationIdRef.current,
          force_model: forceModel || null,
          runtime,
          codex_model: preferences?.codex_model || null,
          reasoning_effort: preferences?.reasoning_effort || null,
          context_files: attached,
          muse_model: preferences?.muse_model || null,
          muse_effort: preferences?.muse_effort || null,
          kimi_model: preferences?.kimi_model || null,
          claude_model: preferences?.claude_model || null,
          claude_effort: preferences?.claude_effort || null,
          plan_mode: usePlanMode,
        }),
        signal: controller.signal,
      });

      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        throw new Error(typeof detail.detail === "string" ? detail.detail : `Request failed (${res.status})`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let receivedDone = false;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop();

        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          let chunk;
          try { chunk = JSON.parse(line.slice(5).trim()); }
          catch { continue; }

          // Usage may accompany terminal or token events as well as arrive alone.
          if (chunk.usage) updateAssistant(m => ({ ...m, usage: chunk.usage }));

          // Notes that arrived after the agent's last step: hand them back.
          if (chunk.unsent_steering?.length) {
            const late = chunk.unsent_steering;
            updateAssistant(m => {
              const left = [...late];
              const steers = (m.steers || []).map(note => {
                const index = note.status === "queued" ? left.indexOf(note.text) : -1;
                if (index < 0) return note;
                left.splice(index, 1);
                return { ...note, status: "unsent" };
              });
              return { ...m, steers, notice: "Your note arrived after the agent's last step, so it was not delivered. It is back in the message box." };
            });
            setInput(previous => previous.trim() ? previous : late.join("\n\n"));
          }

          if (chunk.conversation_id) {
            // Backend created or confirmed the conversation this turn belongs to.
            conversationIdRef.current = chunk.conversation_id;
            setConversationId(chunk.conversation_id);
            setChatRuntime(turnRuntime.current);

          } else if (chunk.meta) {
            // Routing metadata — model, task type, classifier source/confidence, reason
            updateAssistant(m => ({
              ...m,
              model: { display_name: chunk.model, provider: chunk.provider || "auto" },
              taskType: chunk.task_type,
              sticky: !!chunk.sticky,
              classificationSource: chunk.classification_source || null,
              confidence: typeof chunk.confidence === "number" ? chunk.confidence : null,
              routingReason: chunk.reason || null,
              planMode: !!chunk.plan_mode,
              permissionMode: chunk.permission_mode || null,
              skillsLoaded: chunk.skills_loaded || [],
              timings: { routing_ms: chunk.routing_ms },
            }));

          } else if (chunk.plan) {
            setPlan(chunk.plan);

          } else if (chunk.steer) {
            // Queued notes reached the agent at this step.
            const delivered = [...(chunk.messages || [])];
            updateAssistant(m => ({
              ...m,
              steers: (m.steers || []).map(note => {
                const index = note.status === "queued" ? delivered.indexOf(note.text) : -1;
                if (index < 0) return note;
                delivered.splice(index, 1);
                return { ...note, status: "delivered" };
              }),
            }));

          } else if (chunk.checkpoint && typeof chunk.checkpoint === "object" && !chunk.done) {
            // Workspace snapshot taken before this turn's first change.
            updateAssistant(m => ({ ...m, checkpoint: { id: chunk.checkpoint.id, label: chunk.checkpoint.label, restored: false } }));
            setHasCheckpoints(true);

          } else if (typeof chunk.reasoning === "string") {
            updateAssistant(m => ({ ...m, reasoning: ((m.reasoning || "") + chunk.reasoning).slice(-20000) }));

          } else if (chunk.notice) {
            updateAssistant(m => ({ ...m, notice: chunk.notice }));

          } else if (chunk.codex_diff !== undefined) {
            updateAssistant(m => ({ ...m, diffs: [{ path: "Workspace changes", diff: chunk.codex_diff }] }));

          } else if (chunk.question_required) {
            setPendingApprovals(previous => [...previous, {
              action_id: chunk.action_id, questions: chunk.questions, runtime: chunk.runtime || "codex",
              kind: chunk.kind || "question", tool: chunk.tool, summary: chunk.summary, detail: chunk.detail, reason: chunk.reason,
            }]);

          } else if (chunk.approval_resolved) {
            setPendingApprovals(previous => previous.filter(action => action.action_id !== chunk.action_id));

          } else if (chunk.timing) {
            updateAssistant(m => ({ ...m, timings: chunk }));

          } else if (chunk.token) {
            // Streaming text token
            updateAssistant(m => ({ ...m, content: m.content + chunk.token, nudging: false }));

          } else if (chunk.tool_start) {
            // Tool is starting — add it to toolCalls as pending
            updateAssistant(m => ({
              ...m,
              nudging: false,
              toolCalls: [...(m.toolCalls || []), {
                id: chunk.tool_call_id,
                name: chunk.tool_start,
                args: chunk.args || {},
                result: null,
              }],
            }));

            // The plan tool's args ARE the new plan — show it immediately,
            // no need to wait for the tool result.
            if (chunk.tool_start === "update_plan" && Array.isArray(chunk.args?.items)) {
              setPlan(chunk.args.items);
            }

          } else if (chunk.tool_result) {
            if (["register_model", "configure_model", "test_model"].includes(chunk.tool_result)) onModelsChanged?.();
            // Tool finished — update the last pending tool entry
            updateAssistant(m => {
              const calls = [...(m.toolCalls || [])];
              // Find the last entry with this tool name that has no result yet
              const idx = calls.findIndex(c => chunk.tool_call_id
                ? c.id === chunk.tool_call_id
                : c.name === chunk.tool_result && c.result == null);
              if (idx >= 0) calls[idx] = { ...calls[idx], result: chunk.preview, success: chunk.success };
              return { ...m, toolCalls: calls };
            });

          } else if (chunk.diff) {
            // A write_file/edit_file call changed an existing file — show
            // exactly what changed, not just that the tool "succeeded".
            updateAssistant(m => ({
              ...m,
              diffs: [...(m.diffs || []), { path: chunk.path, diff: chunk.unified_diff }],
            }));

          } else if (chunk.nudge) {
            // Agent finished a reply but left code unverified — it's about
            // to loop back and check its work before really answering.
            updateAssistant(m => ({ ...m, nudging: true, nudgeFiles: chunk.files || [] }));

          } else if (chunk.done) {
            receivedDone = true;
            setContextFiles([]);
            // The engine drops its unanswered approvals when a turn ends.
            setPendingApprovals(previous => turnRuntime.current !== "api" ? [] : previous.filter(item => item.kind !== "approval"));
            // Stream complete — fold any final metadata from the done event
            updateAssistant(m => ({
              ...m,
              streaming: false,
              nudging: false,
              content: chunk.response ?? m.content,
              timings: chunk.timings || m.timings,
              usage: chunk.usage || m.usage,
              model: chunk.model_used
                ? { display_name: chunk.model_used, provider: m.model?.provider || "auto" }
                : m.model,
              taskType: chunk.task_type || m.taskType,
              routingReason: chunk.routing_reason || m.routingReason,
            }));

          } else if (chunk.error) {
            receivedDone = true;
            setStatusError(chunk.error);
            setPendingApprovals(previous => previous.filter(item => item.kind !== "approval"));
            updateAssistant(m => ({
              ...m,
              content: m.content + `\n\n⚠️ Error: ${chunk.error}`,
              streaming: false,
              nudging: false,
            }));
          }
        }
      }

      if (!receivedDone && !controller.signal.aborted) {
        updateAssistant(m => ({ ...m, streaming: false, notice: m.notice || "The response ended before completion. Check the connection before retrying." }));
      }

      // Refresh rail + plan panel from backend truth
      fetchConversations();
      if (conversationIdRef.current) {
        try {
          const pr = await fetch(`${API}/conversations/${conversationIdRef.current}/plan`);
          const pd = await pr.json();
          if (pd.plan) setPlan(pd.plan);
        } catch { /* ignore */ }
      }
    } catch (e) {
      if (e.name !== "AbortError") {
        updateAssistant(m => ({
          ...m,
          content: m.content || `Could not complete this task: ${e.message}`,
          streaming: false,
        }));
        setStatusError(e.message);
      }
    } finally {
      setLoading(false);
      abortRef.current = null;
      updateAssistant(m => ({ ...m, streaming: false }));
    }
  }

  async function answerQuestions(answers) {
    const action = pendingApprovals[0];
    if (!action || decisionBusy) return;
    setDecisionBusy(true);
    try {
      await api(`/connections/${action.runtime}/answer`, { method: "POST", body: {
        conversation_id: conversationIdRef.current, action_id: action.action_id, answers,
      } });
      setPendingApprovals(previous => previous.filter(item => item.action_id !== action.action_id));
    } catch (e) { setStatusError(e.message); }
    finally { setDecisionBusy(false); }
  }

  function markRestored(checkpointId, restored = true) {
    setMessages(previous => previous.map(m => m.checkpoint?.id === checkpointId
      ? { ...m, checkpoint: { ...m.checkpoint, restored } } : m));
  }

  function showRestore(result) {
    markRestored(result.restored);
    setNotice(restoreSummary(result));
    setLastRestore(result.undo_checkpoint ? { checkpointId: result.restored, undoCheckpoint: result.undo_checkpoint } : null);
  }

  async function undoRestore() {
    const cid = conversationIdRef.current;
    if (!cid || !lastRestore || loading || restoreBusy) return;
    setRestoreBusy(true); setStatusError("");
    try {
      await api(`/conversations/${cid}/checkpoints/${lastRestore.undoCheckpoint}/restore`, { method: "POST" });
      markRestored(lastRestore.checkpointId, false);
      setHasCheckpoints(true);
      setLastRestore(null);
      setNotice("Restore undone: the files are back to how they were just before it.");
    } catch (e) { setStatusError(e.message); }
    finally { setRestoreBusy(false); }
  }

  async function restoreCheckpoint(checkpoint) {
    const cid = conversationIdRef.current;
    if (!cid || loading || restoreBusy) return;
    if (!confirm("Put the workspace files back the way they were before this turn?\n\nThis also undoes file changes made after it. You can undo the restore afterwards.")) return;
    setRestoreBusy(true); setStatusError("");
    try {
      showRestore(await api(`/conversations/${cid}/checkpoints/${checkpoint.id}/restore`, { method: "POST" }));
    } catch (e) { setStatusError(e.message); }
    finally { setRestoreBusy(false); }
  }

  async function undoLastChange() {
    const cid = conversationIdRef.current;
    if (!cid || loading || restoreBusy) return;
    if (!confirm("Undo the agent's latest file changes in this chat?\n\nYou can undo the restore afterwards.")) return;
    setRestoreBusy(true); setStatusError("");
    try {
      showRestore(await api(`/conversations/${cid}/undo`, { method: "POST" }));
    } catch (e) {
      if (/nothing to undo/i.test(e.message)) { setHasCheckpoints(false); setNotice(e.message + "."); }
      else setStatusError(e.message);
    } finally { setRestoreBusy(false); }
  }

  function implementPlan() {
    setPlanMode(false);
    send("Implement the plan above. Follow it step by step and verify the result.", { planMode: false });
  }

  const actionsRef = useRef({});
  actionsRef.current = { restoreCheckpoint, implementPlan };
  const onRestore = useCallback(checkpoint => actionsRef.current.restoreCheckpoint(checkpoint), []);
  const onImplementPlan = useCallback(() => actionsRef.current.implementPlan(), []);

  async function stop() {
    if (turnRuntime.current !== "api" && conversationIdRef.current) {
      try { await api(`/connections/${turnRuntime.current}/stop`, { method: "POST", body: { conversation_id: conversationIdRef.current } }); }
      catch (e) { setStatusError(`Could not confirm stop: ${e.message}`); }
    }
    abortRef.current?.abort();
    updateAssistant(m => ({ ...m, streaming: false }));
    setPendingApprovals([]);
  }

  function onKey(e) {
    if (e.key === "Enter" && !e.shiftKey && (preferences?.enter_to_send || e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
  }

  function autoResize(e) {
    e.target.style.height = "auto";
    e.target.style.height = Math.min(e.target.scrollHeight, 160) + "px";
  }

  async function addContext() {
    if (window.asrar?.chooseContextFiles) {
      try {
        const files = await window.asrar.chooseContextFiles();
        setContextFiles(previous => [...new Set([...previous, ...files])].slice(0, 8));
      } catch (e) { setStatusError(e.message); }
    } else setShowContextInput(previous => !previous);
  }

  function exportConversation() {
    const content = messages.map(message => `## ${message.role === "user" ? "You" : "Asrār"}\n\n${message.content}`).join("\n\n---\n\n");
    const url = URL.createObjectURL(new Blob([content], { type: "text/markdown;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url; link.download = `asrar-${conversationId || "chat"}.md`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <div className="chat-with-rail">
      <div className="chat-container">
        <div className="chat-minimal-toolbar">
          <details className="chats-menu" ref={chatsMenuRef}>
            <summary aria-label="Open chats"><span>Chats</span><span className="chats-menu-chevron" aria-hidden="true">⌄</span></summary>
            <div className="chats-dropdown">
              <div className="chats-dropdown-header">
                <span>Conversations</span>
                <button className="chats-new-button" disabled={loading} onClick={() => { newChat(); closeChatsMenu(); }} title="Ctrl/Cmd+Shift+O">+ New chat</button>
              </div>
              <input className="conversation-search" aria-label="Search conversations" placeholder="Search chats…" value={search} onChange={e => setSearch(e.target.value)} />
              <div className="chats-dropdown-list">
                {conversations.filter(c => c.title.toLowerCase().includes(search.toLowerCase())).map(c => (
                  <div key={c.id} className={`chats-dropdown-row ${c.id === conversationId ? "active" : ""}`}>
                    <button className="chats-open-button" disabled={loading} aria-current={c.id === conversationId ? "true" : undefined} onClick={() => { loadConversation(c.id); closeChatsMenu(); }}>
                      <span>{c.title}</span><small>{relativeLabel(c.updated_at)}</small>
                    </button>
                    <button className="chats-delete-button" onClick={e => deleteConversation(c.id, e)} aria-label={`Delete ${c.title}`} title="Delete chat" disabled={loading}>×</button>
                  </div>
                ))}
                {!conversations.some(c => c.title.toLowerCase().includes(search.toLowerCase())) && <div className="chats-dropdown-empty">{search ? "No matching chats" : "No saved chats yet"}</div>}
              </div>
            </div>
          </details>
          <span className="chat-current-title">{conversations.find(c => c.id === conversationId)?.title || "New chat"}</span>
          {conversationId && hasCheckpoints && <button className="chat-export-button" disabled={loading || restoreBusy} onClick={undoLastChange} title="Restore the files the agent changed in its latest turn">{restoreBusy ? "Restoring…" : "Undo changes ↶"}</button>}
          {messages.length > 0 && <button className="chat-export-button" disabled={loading} onClick={exportConversation}>Export ↓</button>}
        </div>
        <PlanPanel items={plan} />
        {runtimeMismatch && <div className="notice">This chat uses another runtime. Start a new chat to switch.</div>}
        <div className="chat-messages" onScroll={event => {
          const element = event.currentTarget;
          const near = element.scrollHeight - element.scrollTop - element.clientHeight < 100;
          stickToBottom.current = near; setAwayFromBottom(!near);
        }}>
          {messages.length === 0 ? (
            <div className="chat-empty">
              <div className="chat-empty-symbol"><img src={nalaynSymbol} alt="Nalayn symbol" /></div>
              <div className="welcome-invocation">
                <div className="welcome-bismillah" lang="ar" dir="rtl">بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ</div>
              </div>
              <div className="chat-empty-title">How can I help?</div>
              <div className="starter-grid">{["Explore this project", "Find a bug", "Build a feature"].map(prompt => <button key={prompt} onClick={() => setInput(prompt)}>{prompt}<span>↗</span></button>)}</div>
            </div>
          ) : (
            messages.map((m, i) => <Message key={i} msg={m} showActivity={preferences?.show_activity !== false}
              onRestore={onRestore} restoreDisabled={loading || restoreBusy}
              onImplementPlan={i === messages.length - 1 && !loading && runtime === "api" ? onImplementPlan : undefined} />)
          )}
          <div ref={bottomRef} />
        </div>
        {awayFromBottom && <button className="jump-latest" onClick={() => { stickToBottom.current = true; bottomRef.current?.scrollIntoView({ behavior: "smooth" }); }}>Jump to latest ↓</button>}

        {pendingApprovals[0]?.kind === "approval"
          ? <ApprovalBanner key={pendingApprovals[0].action_id} pending={pendingApprovals[0]} onAnswer={answerQuestions} busy={decisionBusy} />
          : pendingApprovals[0]?.questions && <QuestionBanner key={pendingApprovals[0].action_id} pending={pendingApprovals[0]} onAnswer={answerQuestions} busy={decisionBusy} />}
        {notice && <div className="notice chat-notice" role="status"><span>{notice}</span>
          {lastRestore && <button className="chat-notice-action" disabled={loading || restoreBusy} onClick={undoRestore}>Undo restore</button>}
          <button aria-label="Dismiss" onClick={() => { setNotice(""); setLastRestore(null); }}>✕</button></div>}
        {statusError && (!loading || pendingApprovals.length > 0) && <div className="chat-error" role="alert"><span>{statusError}</span>{lastPrompt && !loading && <button onClick={() => { setInput(lastPrompt); setStatusError(""); }}>Edit & retry prompt</button>}</div>}

        <div className="chat-input-area">
          {runtime !== "api" && contextFiles.length > 0 && <div className="context-files">{contextFiles.map(file => <span key={file} title={file}>{file.split(/[\\/]/).pop()}<button aria-label={`Remove ${file}`} disabled={loading} onClick={() => setContextFiles(previous => previous.filter(value => value !== file))}>✕</button></span>)}</div>}
          {showContextInput && runtime !== "api" && <div className="context-input"><input aria-label="Workspace file path" placeholder="Path relative to your workspace" value={contextPath} onChange={e => setContextPath(e.target.value)} /><button className="secondary-btn" disabled={!contextPath.trim() || loading || contextFiles.length >= 8} onClick={() => { setContextFiles(previous => [...new Set([...previous, contextPath.trim()])].slice(0, 8)); setContextPath(""); setShowContextInput(false); }}>Add file</button></div>}
          <div className="chat-input-row">
            <textarea
              className="chat-textarea"
              aria-label="Message Asrār"
              placeholder={runtimeMismatch ? "Start a new chat to switch…"
                : loading ? (turnRuntime.current === "api" ? "Add a note for the running task…" : "Working…")
                : planMode && runtime === "api" ? "Describe what to plan. Nothing will be changed…" : "Message Asrār…"}
              disabled={runtimeMismatch}
              value={input}
              onChange={e => { setInput(e.target.value); autoResize(e); }}
              onKeyDown={onKey}
              rows={1}
            />
            <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
              {loading && turnRuntime.current === "api" && input.trim() && <button className="send-btn" aria-label="Send note to the running task" title="The agent reads it at its next step" onClick={() => send()}>↑</button>}
              {loading
                ? <button className="send-btn" aria-label="Stop task" onClick={stop} style={{ background: "var(--red)" }}>■</button>
                : <button className="send-btn" aria-label="Send message" onClick={send} disabled={!input.trim() || !preferences || runtimeMismatch}>↑</button>
              }
            </div>
          </div>
          <div className="input-hint">
            {runtime !== "api" && <button className="attach-button" disabled={loading || contextFiles.length >= 8 || runtimeMismatch} onClick={addContext}>+ Add workspace file</button>}
            {runtime === "api" && <button type="button" className={`plan-toggle ${planMode ? "on" : ""}`} aria-label="Plan mode" aria-pressed={planMode} disabled={loading || runtimeMismatch} onClick={() => setPlanMode(value => !value)} title="Investigate and propose a plan without changing files">{planMode ? "◉ Plan mode" : "○ Plan mode"}</button>}
            {preferences?.enter_to_send ? "Enter to send" : "Ctrl/Cmd+Enter to send"}
          </div>
        </div>
      </div>
    </div>
  );
}
