import { useRef, useState } from "react";
import Icon from "../Icon";
import { Segmented, Spinner, Switch } from "../ui/Controls";
import { Cell, Group } from "../ui/List";
import { useConfirm } from "../ui/Sheet";
import { SettingsPage } from "./Page";
import { ACCENTS, TEXT_SIZES } from "../../appearance";

const LOOKS = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "carbon", label: "Carbon" },
  { value: "grain", label: "Grain" },
  { value: "system", label: "Automatic" },
];

function Slider({ label, value, min, max, step = 1, onChange, before, after, format }) {
  const percent = ((value - min) / (max - min)) * 100;
  return (
    <div className="slider-row">
      {before}
      <input type="range" className="ios" aria-label={label} min={min} max={max} step={step} value={value}
        aria-valuetext={format ? format(value) : undefined} style={{ "--p": `${percent}%` }}
        onChange={event => onChange(Number(event.target.value))} />
      {after}
    </div>
  );
}

export default function AppearanceSettings({
  preferences, appearance, onAppearanceChange, onAppearanceReset,
  wallpapers, wallpaper, onWallpaperChange, onWallpaperUpload, onWallpaperRemove, wallpaperStorageError,
}) {
  const confirm = useConfirm();
  const fileInput = useRef(null);
  const [uploading, setUploading] = useState(false);
  const [wallpaperError, setWallpaperError] = useState("");
  const look = appearance.mode || preferences?.theme || "dark";
  const accent = ACCENTS.find(item => item.id === appearance.accent) || ACCENTS[0];
  const change = (changes, transition = false) => onAppearanceChange(changes, { transition });

  async function upload(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setUploading(true); setWallpaperError("");
    try { await onWallpaperUpload(file); }
    catch (e) { setWallpaperError(e.message); }
    finally { setUploading(false); }
  }

  async function remove(item) {
    const ok = await confirm({
      title: `Remove “${item.name}”?`, message: "The image is deleted from Asrār on this device.",
      confirmLabel: "Remove", destructive: true, icon: "trash",
    });
    if (!ok) return;
    setWallpaperError("");
    try { await onWallpaperRemove(item.id); }
    catch (e) { setWallpaperError(e.message); }
  }

  async function reset() {
    const ok = await confirm({
      title: "Reset appearance?", message: "Look, accent colour, background, text size and motion go back to their defaults. Uploaded wallpapers are kept.",
      confirmLabel: "Reset", icon: "arrow_counterclockwise",
    });
    if (ok) onAppearanceReset();
  }

  function onLookKey(event) {
    const index = LOOKS.findIndex(item => item.value === look);
    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = LOOKS[(index + step + LOOKS.length) % LOOKS.length];
    change({ mode: next.value }, true);
    requestAnimationFrame(() => document.querySelector(`.looks [data-look-value="${next.value}"]`)?.focus());
  }

  function onSwatchKey(event) {
    const index = ACCENTS.findIndex(item => item.id === accent.id);
    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = ACCENTS[(index + step + ACCENTS.length) % ACCENTS.length];
    change({ accent: next.id }, true);
    requestAnimationFrame(() => document.querySelector(`.swatches [data-accent-value="${next.id}"]`)?.focus());
  }

  const wallpaperOn = appearance.background === "wallpaper";
  const error = wallpaperError || wallpaperStorageError;

  return (
    <SettingsPage title="Appearance">
      <Group header="Look">
        <div className="looks" role="radiogroup" aria-label="Look" onKeyDown={onLookKey}>
          {LOOKS.map(item => (
            <button key={item.value} type="button" role="radio" className="look" aria-checked={look === item.value}
              tabIndex={look === item.value ? 0 : -1} data-look-value={item.value} onClick={() => change({ mode: item.value }, true)}>
              <span className="mini" data-look={item.value} aria-hidden="true">
                <i className="m-side" /><i className="m-b1" /><i className="m-b2" /><i className="m-b3" />
              </span>
              <span>{item.label}</span>
              <span className="radio" aria-hidden="true"><Icon name="checkmark" weight="bold" /></span>
            </button>
          ))}
        </div>
      </Group>

      <Group header="Accent colour" action={<span className="group-h-value">{accent.name}</span>}
        footer="Used for buttons, switches, links and selection.">
        <div className="swatches" role="radiogroup" aria-label="Accent colour" onKeyDown={onSwatchKey}>
          {ACCENTS.map(item => (
            <button key={item.id} type="button" role="radio" className="swatch" aria-checked={accent.id === item.id}
              aria-label={item.name} title={item.name} tabIndex={accent.id === item.id ? 0 : -1} data-accent-value={item.id}
              style={{ "--c": item.swatch }} onClick={() => change({ accent: item.id }, true)} />
          ))}
        </div>
      </Group>

      <Group header="Background" footer={wallpaperOn ? "Panels turn frosted over the wallpaper. JPG, PNG or WebP up to 12 MB." : "A plain window background. Choose Wallpaper to set an image behind frosted panels."}>
        <div className="cell-block seg-cell">
          <Segmented label="Background" value={appearance.background}
            options={[{ value: "plain", label: "Plain" }, { value: "wallpaper", label: "Wallpaper" }]}
            onChange={value => change({ background: value }, true)} />
        </div>
        {wallpaperOn && <>
          <div className="cell-block">
            <div className="walls" role="radiogroup" aria-label="Wallpaper">
              {wallpapers.map(item => (
                <div key={item.id} className="wall-wrap">
                  <button type="button" role="radio" className="wall" aria-checked={wallpaper === item.id} aria-label={item.name} title={item.name}
                    style={{ backgroundImage: `url("${item.image}")` }} onClick={() => onWallpaperChange(item.id)} />
                  {item.custom && <button type="button" className="wall-remove" aria-label={`Remove ${item.name}`} title="Remove" onClick={() => remove(item)}>
                    <Icon name="xmark" weight="bold" />
                  </button>}
                </div>
              ))}
              <button type="button" className="wall add" aria-label="Add a wallpaper" title="Add a wallpaper" disabled={uploading}
                onClick={() => fileInput.current?.click()}>
                {uploading ? <Spinner label="Adding" /> : <Icon name="plus" />}
              </button>
              <input ref={fileInput} type="file" accept="image/jpeg,image/png,image/webp" hidden onChange={upload} />
            </div>
          </div>
          <div className="cell-block">
            <div className="slider-label"><span>Dimming</span><span className="val">{appearance.dim}%</span></div>
            <Slider label="Wallpaper dimming" value={appearance.dim} min={0} max={80} format={value => `${value}%`}
              onChange={value => change({ dim: value })}
              before={<Icon name="sun_max" />} after={<Icon name="moon" />} />
          </div>
        </>}
      </Group>
      {error && <div className="banner error"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>}

      <Group header="Text size" action={<span className="group-h-value">{appearance.textSize} pt</span>} footer="Applies to messages and the message box.">
        <div className="cell-block">
          <Slider label="Text size" value={appearance.textSize} min={TEXT_SIZES.min} max={TEXT_SIZES.max} format={value => `${value} points`}
            onChange={value => change({ textSize: value })}
            before={<span className="size-a small" aria-hidden="true">A</span>} after={<span className="size-a large" aria-hidden="true">A</span>} />
          <p className="text-preview" style={{ fontSize: `${appearance.textSize}px` }}>Messages will look like this.</p>
        </div>
      </Group>

      <Group header="Motion" footer="When off, Asrār follows your system's reduce motion setting.">
        <Cell title="Reduce motion" sub="Replaces slides and springs with short fades.">
          <Switch label="Reduce motion" checked={appearance.motion === "reduce"} onChange={value => change({ motion: value ? "reduce" : "auto" })} />
        </Cell>
      </Group>

      <Group>
        <Cell title="Reset appearance" tint center onClick={reset} />
      </Group>
    </SettingsPage>
  );
}
