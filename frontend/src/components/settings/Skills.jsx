import { useEffect, useState } from "react";
import Icon from "../Icon";
import { Spinner, Switch, Tile } from "../ui/Controls";
import { Cell, Group } from "../ui/List";
import { DetailHead, SettingsPage, SubStack, useSave, useSubPages } from "./Page";
import Markdown from "../chat/Markdown";
import { api } from "../../api";

// SKILL.md files start with YAML front matter; the body is the playbook.
const body = content => (content || "").replace(/^---\n[\s\S]*?\n---\n?/, "").trim();

function SkillList({ skills, error, loading, onOpen, preferences, savePreferences }) {
  const save = useSave(savePreferences);
  const humanizer = skills.some(skill => skill.name === "humanizer");
  return (
    <SettingsPage title="Skills">
      <Group header="Writing" footer={<>Emails, posts, docs and marketing copy get the <code>$humanizer</code> playbook, so the text reads like a person wrote it. Coding and ordinary chat are unaffected.</>}>
        <Cell icon="square_pencil" color="var(--orange)" title="Humanize writing automatically"
          sub={humanizer || loading ? "Apply $humanizer when a message asks for writing." : "The humanizer skill is missing from the skills folder."}>
          <Switch label="Humanize writing automatically" checked={preferences?.humanize_writing !== false} disabled={!preferences}
            onChange={value => save({ humanize_writing: value })} />
        </Cell>
      </Group>
      <Group header={`${skills.length} available`} footer={<>Asrār picks the relevant playbooks for each task. To ask for one, type <code>$skill-name</code> in chat, or <code>/plugin:skill</code> for a plugin skill.</>}>
        {loading && <Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} />}
        {!loading && !skills.length && <Cell title={error || "No skills found."} />}
        {skills.map(skill => (
          <Cell key={skill.name} icon="wand_stars" color="var(--purple)" title={<span className="mono">${skill.name}</span>} sub={skill.description}
            data-nav-key={`skill:${skill.name}`} chevron onClick={() => onOpen(skill.name)} />
        ))}
      </Group>
    </SettingsPage>
  );
}

function SkillDetail({ name, onBack }) {
  const [skill, setSkill] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api(`/skills/${encodeURIComponent(name)}`).then(data => { if (live) setSkill(data.skill); }).catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [name]);
  return (
    <SettingsPage title={`$${name}`} back={{ label: "Skills", onClick: onBack }}>
      <DetailHead icon="wand_stars" color="var(--purple)" title={<span className="mono">${name}</span>} sub={skill?.description} />
      {error && <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>}
      {!skill && !error && <Group><Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} /></Group>}
      {skill && <>
        <Group header="Instructions">
          <div className="cell-block skill-body"><Markdown text={body(skill.content)} /></div>
        </Group>
        {skill.path && <Group header="File"><Cell title={<span className="mono selectable">{skill.path}</span>} /></Group>}
      </>}
    </SettingsPage>
  );
}

export default function Skills({ preferences, savePreferences }) {
  const nav = useSubPages();
  const [skills, setSkills] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api("/skills").then(data => { if (live) setSkills(data.skills || []); })
      .catch(e => { if (live) setError(e.message); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, []);
  return (
    <SubStack nav={nav}>
      {nav.current
        ? <SkillDetail name={nav.current.name} onBack={nav.pop} />
        : <SkillList skills={skills} error={error} loading={loading} preferences={preferences} savePreferences={savePreferences}
            onOpen={name => nav.push({ key: `skill:${name}`, name }, `skill:${name}`)} />}
    </SubStack>
  );
}
