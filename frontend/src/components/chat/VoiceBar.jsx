import Icon from "../Icon";

const STATUS = {
  connecting: "Starting voice…",
  listening: "Listening",
  hearing: "Listening",
  thinking: "Thinking…",
  speaking: "Speaking",
  muted: "Microphone off",
};

// The voice-mode strip above the message box: a live orb, what Asrār is doing,
// captions, and quick controls. Shown while voice mode is on.
export default function VoiceBar({ state, level, caption, working, latency, error, muted, onMute, onStopSpeaking, onClose }) {
  const label = working && state === "listening" ? "Working on it…" : STATUS[state] || "Voice";
  const scale = state === "hearing" ? 1 + Math.min(level || 0, 1) * 0.45 : 1;
  return (
    <div className={`voice-bar state-${state}${working ? " working" : ""}`} role="status" aria-live="polite">
      <span className="voice-orb" style={{ transform: `scale(${scale.toFixed(3)})` }} aria-hidden="true">
        <span className="voice-orb-core" />
      </span>
      <div className="voice-text">
        <span className="voice-status">{label}{latency ? <span className="voice-latency"> · replied in {latency}</span> : null}</span>
        {error
          ? <span className="voice-caption error">{error}</span>
          : caption ? <span className="voice-caption">{caption}</span> : <span className="voice-caption hint">Just talk. Press Esc to stop me speaking.</span>}
      </div>
      {state === "speaking" && (
        <button type="button" className="icon-btn sm" onClick={onStopSpeaking} aria-label="Stop speaking" title="Stop speaking (Esc)">
          <Icon name="stop_fill" />
        </button>
      )}
      <button type="button" className={`icon-btn sm${muted ? " on" : ""}`} onClick={onMute} aria-pressed={muted}
        aria-label={muted ? "Turn microphone on" : "Turn microphone off"} title={muted ? "Unmute" : "Mute"}>
        <Icon name={muted ? "mic_slash_fill" : "mic_fill"} />
      </button>
      <button type="button" className="icon-btn sm" onClick={onClose} aria-label="End voice mode" title="End voice mode (Ctrl+D)">
        <Icon name="xmark" />
      </button>
    </div>
  );
}
