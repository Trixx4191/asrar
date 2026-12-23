import NavStack from "../ui/NavStack";
import General from "./General";
import AppearanceSettings from "./AppearanceSettings";
import Permissions from "./Permissions";
import Models from "./Models";
import Accounts from "./Accounts";
import MCPServers from "./MCPServers";
import Skills from "./Skills";
import Plugins from "./Plugins";
import Activity from "./Activity";
import Routines from "./Routines";
import About from "./About";
import Voice from "./Voice";
import Telegram from "./Telegram";

const PAGES = {
  general: General,
  appearance: AppearanceSettings,
  permissions: Permissions,
  voice: Voice,
  telegram: Telegram,
  models: Models,
  accounts: Accounts,
  mcp: MCPServers,
  plugins: Plugins,
  skills: Skills,
  activity: Activity,
  routines: Routines,
  about: About,
};

// The detail column while Settings is open. Choosing a section in the
// sidebar cross-fades to it; each section pushes its own sub-pages.
export default function SettingsView({ section, sub, token, ...props }) {
  const Page = PAGES[section] || General;
  return (
    <NavStack pageKey={`${section}:${token}`} direction="fade" className="settings-stack">
      <Page sub={sub} {...props} />
    </NavStack>
  );
}
