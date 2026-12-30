import { Cell, Group } from "../ui/List";
import { StatusPill } from "../ui/Controls";
import { SettingsPage } from "./Page";
import { openExternal } from "../../api";
import { version } from "../../../package.json";
import logo from "../../assets/asrar-logo.png";

const IS_MAC = /mac/i.test(navigator.platform || "") || window.asrar?.platform === "darwin";
const MOD = IS_MAC ? "⌘" : "Ctrl";

const SHORTCUTS = [
  ["New chat", `${MOD} ⇧ O`],
  ["Search chats", `${MOD} K`],
  ["Show or hide the sidebar", `${MOD} ⇧ S`],
  ["Open or close Settings", `${MOD} ,`],
  ["Send a message", `${MOD} Return`],
  ["Back, in Settings", "Alt ←"],
];

const CREDITS = [
  { name: "Phosphor Icons", license: "MIT License", url: "https://phosphoricons.com/" },
  { name: "LobeHub Icons", license: "MIT License. Company logos are trademarks of their owners.", url: "https://github.com/lobehub/lobe-icons" },
  { name: "Inter", license: "SIL Open Font License 1.1", url: "https://rsms.me/inter/" },
  { name: "Amiri", license: "SIL Open Font License 1.1", url: "https://www.amirifont.org/" },
  { name: "React", license: "MIT License", url: "https://react.dev/" },
];

export default function About({ backendOk }) {
  return (
    <SettingsPage title="About Asrār">
      <div className="about-head">
        <div className="app-icon"><img src={logo} alt="" draggable="false" /></div>
        <h2>Asrār <span className="ar" lang="ar" dir="rtl">أسرار</span></h2>
        <p>Version {version}</p>
      </div>

      <Group>
        <Cell title="Version" value={version} mono />
        <Cell title="Local backend">
          <StatusPill color={backendOk ? "var(--green)" : backendOk === false ? "var(--red)" : "var(--gray)"}>
            {backendOk ? "Running" : backendOk === false ? "Not responding" : "Checking…"}
          </StatusPill>
        </Cell>
        {window.asrar?.platform && <Cell title="Platform" value={window.asrar.platform} />}
      </Group>

      <Group header="Keyboard shortcuts">
        {SHORTCUTS.map(([label, keys]) => <Cell key={label} title={label} value={<kbd>{keys}</kbd>} />)}
      </Group>

      <Group header="Acknowledgements" footer="Asrār bundles these so it works fully offline.">
        {CREDITS.map(item => (
          <Cell key={item.name} title={item.name} sub={item.license} chevron onClick={() => openExternal(item.url).catch(() => {})} />
        ))}
      </Group>
    </SettingsPage>
  );
}
