import { useEffect, useState } from "react";
import Icon from "../Icon";
import { Segmented, StatusPill, Switch } from "../ui/Controls";
import { MenuSelect } from "../ui/Menu";
import { Cell, Group } from "../ui/List";
import { api } from "../../api";
import { SettingsPage, useSave } from "./Page";

const SPEEDS = [
  { value: 0.9, label: "Relaxed" },
  { value: 1.05, label: "Natural" },
  { value: 1.25, label: "Quick" },
];
const PATIENCE = [
  { value: 600, label: "Short" },
  { value: 900, label: "Normal" },
  { value: 1500, label: "Long" },
];

function voiceLabel(name) {
  // en_US-lessac-medium → "Lessac (US English)"
  const [locale, speaker] = name.split("-");
  const region = { en_US: "US English", en_GB: "British English" }[locale] || locale;
  return `${(speaker || name).replace(/_/g, " ").replace(/^./, c => c.toUpperCase())} (${region})`;
}

export default function Voice({ preferences, savePreferences, models = [] }) {
  const save = useSave(savePreferences);
  const offline = !preferences;
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState("");
  useEffect(() => {
    api("/voice/status").then(setStatus).catch(error => setStatusError(error.message));
  }, []);

  const enabled = models.filter(model => model.enabled !== false);
  const modelOptions = enabled.map(model => ({ value: model.key, label: model.display_name }));
  const voices = status?.tts?.voices || [];
  const closest = (options, value) => options.reduce((best, option) =>
    (Math.abs(option.value - value) < Math.abs(best.value - value) ? option : best), options[0]).value;

  return (
    <SettingsPage title="Voice">
      {offline && <div className="banner warning"><Icon name="wifi_exclamationmark" /><span className="banner-text">Connecting to the local backend…</span></div>}
      {statusError && <div className="banner error"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{statusError}</span></div>}

      <Group header="Talking to Asrār"
        footer="Press the Voice button in a chat, or Ctrl+D, then just talk. Asrār notices when you've finished, answers out loud and does the task. Esc stops it speaking; say “stop” to cancel a task.">
        <Cell icon="waveform" color="var(--pink)" title="Voice chat"
          sub={status ? (status.ready ? "Ready" : (status.stt?.message || status.tts?.message || "Not fully set up")) : "Checking…"}>
          <StatusPill color={status?.ready ? "var(--green)" : "var(--orange)"}>{status?.ready ? "Ready" : status ? "Setup needed" : "…"}</StatusPill>
        </Cell>
        <Cell icon="hand_raised_fill" color="var(--orange)" title="Interrupt by talking"
          sub="Start talking while Asrār speaks and it stops to listen.">
          <Switch label="Interrupt by talking" checked={preferences?.voice_barge_in !== false} disabled={offline}
            onChange={value => save({ voice_barge_in: value })} />
        </Cell>
        <Cell icon="timer" color="var(--teal)" title="Wait before answering"
          sub="How long a silence always ends your turn. Asrār usually answers sooner when you sound finished.">
          <Segmented label="Wait before answering" disabled={offline} options={PATIENCE}
            value={closest(PATIENCE, preferences?.voice_endpoint_ms ?? 900)}
            onChange={value => save({ voice_endpoint_ms: value })} />
        </Cell>
      </Group>

      <Group header="Asrār's voice" footer="Speech is made on this computer with Piper, so replies are spoken without sending text anywhere.">
        <Cell icon="speaker_2_fill" color="var(--blue)" title="Voice">
          <MenuSelect label="Voice" disabled={offline || !voices.length}
            value={voices.includes(preferences?.voice_name) ? preferences.voice_name : voices[0]}
            options={voices.map(name => ({ value: name, label: voiceLabel(name) }))}
            onChange={value => save({ voice_name: value })} />
        </Cell>
        <Cell icon="speedometer" color="var(--indigo)" title="Speaking speed">
          <Segmented label="Speaking speed" disabled={offline} options={SPEEDS}
            value={closest(SPEEDS, preferences?.voice_speed ?? 1.05)}
            onChange={value => save({ voice_speed: value })} />
        </Cell>
      </Group>

      <Group header="Understanding and answering"
        footer="Speech recognition uses Groq's Whisper (your audio clip is sent to Groq once you finish talking). Voice turns use a fast model and short spoken answers; Groq's free tier limits how many steps a minute a task can take.">
        <Cell icon="ear" color="var(--purple)" title="Speech recognition" sub={status?.stt?.model || "Groq Whisper"}>
          <StatusPill color={status?.stt?.ready ? "var(--green)" : "var(--orange)"}>{status?.stt?.ready ? "Groq" : "Needs a Groq key"}</StatusPill>
        </Cell>
        <Cell icon="cube_fill" color="var(--indigo)" title="Model for voice turns">
          <MenuSelect label="Model for voice turns" disabled={offline || !modelOptions.length}
            value={preferences?.voice_model ?? null} placeholder="Choose a model"
            options={modelOptions} onChange={value => save({ voice_model: value })} />
        </Cell>
      </Group>
    </SettingsPage>
  );
}
