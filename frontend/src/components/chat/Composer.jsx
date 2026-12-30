import { forwardRef, useImperativeHandle, useLayoutEffect, useRef } from "react";
import Icon from "../Icon";
import { Button } from "../ui/Controls";

// The message box. Its send button turns into Stop while a task runs; with
// API models, typing during a run offers "Send note" for the running task.
function fileSize(n) {
  if (!Number.isFinite(n)) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

const Composer = forwardRef(function Composer({
  value, onChange, onKeyDown, onSend, onStop, onNote, loading, noteMode, canSend, disabled, placeholder, label,
  planAvailable, planMode, onTogglePlan, planDisabled,
  attachAvailable, onAttach, attachDisabled,
  contextFiles = [], onRemoveContext, contextLocked,
  showContextInput, contextPath, onContextPath, onAddContextPath, contextFull,
  voiceAvailable, voiceOn, onToggleVoice,
  uploads = [], onAddUploads, onRemoveUpload, uploadsLocked,
}, ref) {
  const textarea = useRef(null);
  const picker = useRef(null);
  function onPaste(event) {
    const files = Array.from(event.clipboardData?.files || []);
    if (!files.length || !onAddUploads || uploadsLocked) return;
    event.preventDefault();
    onAddUploads(files);
  }
  useImperativeHandle(ref, () => ({ focus: () => textarea.current?.focus() }), []);
  useLayoutEffect(() => {
    const element = textarea.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 200)}px`;
  }, [value]);
  const kind = loading ? "stop" : canSend ? "send" : "idle";
  return (
    <div className={`composer${disabled ? " disabled" : ""}`}>
      {uploads.length > 0 && (
        <div className="upload-list">
          {uploads.map(item => (
            <span key={item.id} className={`upload-chip ${item.status}`} title={item.error || item.name}>
              {item.preview ? <img src={item.preview} alt="" /> : <span className="upload-icon"><Icon name="doc" /></span>}
              <span className="upload-text">
                <span className="upload-name">{item.name}</span>
                <span className="upload-meta">{item.status === "uploading" ? "Uploading…" : item.status === "error" ? item.error : fileSize(item.size)}</span>
              </span>
              <button type="button" aria-label={`Remove ${item.name}`} disabled={uploadsLocked} onClick={() => onRemoveUpload(item.id)}><Icon name="xmark" /></button>
            </span>
          ))}
        </div>
      )}
      {contextFiles.length > 0 && (
        <div className="context-files">
          {contextFiles.map(file => (
            <span key={file} className="context-chip" title={file}>
              <Icon name="doc_text" />{file.split(/[\\/]/).pop()}
              <button type="button" aria-label={`Remove ${file}`} disabled={contextLocked} onClick={() => onRemoveContext(file)}><Icon name="xmark" /></button>
            </span>
          ))}
        </div>
      )}
      {showContextInput && (
        <div className="context-input">
          <input aria-label="Workspace file path" placeholder="Path relative to your workspace" value={contextPath}
            onChange={event => onContextPath(event.target.value)}
            onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); if (contextPath.trim() && !contextFull) onAddContextPath(); } }} />
          <Button variant="gray" size="sm" disabled={!contextPath.trim() || contextLocked || contextFull} onClick={onAddContextPath}>Add file</Button>
        </div>
      )}
      <textarea ref={textarea} rows={1} aria-label={label} placeholder={placeholder} disabled={disabled} value={value}
        onChange={event => onChange(event.target.value)} onKeyDown={onKeyDown} onPaste={onPaste} />
      <div className="composer-bar">
        {onAddUploads && <>
          <button type="button" className="icon-btn attach-btn" disabled={uploadsLocked} onClick={() => picker.current?.click()}
            aria-label="Attach files" title="Attach files (or drop or paste them)"><Icon name="plus" /></button>
          <input ref={picker} type="file" multiple hidden onChange={event => { onAddUploads(event.target.files); event.target.value = ""; }} />
        </>}
        {planAvailable && (
          <button type="button" className={`chip-toggle${planMode ? " on" : ""}`} aria-pressed={planMode} disabled={planDisabled}
            onClick={onTogglePlan} title="Investigate and propose a plan without changing files">
            <Icon name="list_bullet_below_rectangle" />Plan
          </button>
        )}
        {attachAvailable && (
          <button type="button" className="chip-toggle" disabled={attachDisabled} onClick={onAttach} title="Add up to 8 workspace files as context">
            <Icon name="doc_text" />Workspace file
          </button>
        )}
        <span className="spacer" />
        {noteMode && value.trim() && (
          <button type="button" className="chip-toggle note" onClick={onNote} title="The agent reads it at its next step">
            <Icon name="arrow_turn_down_right" />Send note
          </button>
        )}
        {voiceAvailable && (
          <button type="button" className={`icon-btn mic-btn${voiceOn ? " on" : ""}`} aria-pressed={!!voiceOn}
            onClick={onToggleVoice} title={voiceOn ? "End voice mode (Ctrl+D)" : "Talk to Asrār (Ctrl+D)"}
            aria-label={voiceOn ? "End voice mode" : "Start voice mode"}>
            <Icon name={voiceOn ? "waveform" : "mic"} />
          </button>
        )}
        <button type="button" className={`send ${kind}`} aria-label={kind === "stop" ? "Stop task" : "Send message"}
          title={kind === "stop" ? "Stop" : "Send"} disabled={kind !== "stop" && !canSend} onClick={kind === "stop" ? onStop : onSend}>
          <Icon key={kind === "stop" ? "stop" : "send"} name={kind === "stop" ? "stop_fill" : "arrow_up"} weight="bold" className="send-glyph" />
        </button>
      </div>
    </div>
  );
});

export default Composer;
