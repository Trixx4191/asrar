import ArtifactCard from "./ArtifactCard";
import { artifactKind, artifactTitle, isArtifactBlock } from "./artifacts";
import { memo, useState } from "react";
import Icon from "../Icon";
import { openExternal } from "../../api";

// A small, safe Markdown renderer: paragraphs, headings, lists, tables,
// quotes, inline code, bold and https links, plus fenced code with light
// syntax colouring. Nothing is rendered as raw HTML.

function inline(text) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https:\/\/[^\s)]+\))/g).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) return <code key={index}>{part.slice(1, -1)}</code>;
    const link = part.match(/^\[([^\]]+)\]\((https:\/\/[^\s)]+)\)$/);
    if (link) {
      return <a key={index} href={link[2]} target="_blank" rel="noreferrer noopener"
        onClick={event => { event.preventDefault(); openExternal(link[2]).catch(() => {}); }}>{link[1]}</a>;
    }
    return part;
  });
}

const words = list => new Set(list.split(/\s+/));
const NEVER = "(?!)";
const STRING_DQ = String.raw`"(?:\\.|[^"\\\n])*"`;
const STRING_SQ = String.raw`'(?:\\.|[^'\\\n])*'`;
const NUMBER = String.raw`\b(?:0x[\da-fA-F]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\b`;
const WORD = String.raw`[A-Za-z_$][\w$]*`;
const spec = ({ comment = NEVER, string = NEVER, variable = NEVER, keywords = "" }) => ({
  regex: new RegExp(`(?<c>${comment})|(?<s>${string})|(?<v>${variable})|(?<n>${NUMBER})|(?<w>${WORD})`, "g"),
  keywords: words(keywords),
});

const SPECS = {
  python: spec({
    comment: "#[^\\n]*",
    string: `"""[\\s\\S]*?"""|'''[\\s\\S]*?'''|[rbfu]{0,2}${STRING_DQ}|[rbfu]{0,2}${STRING_SQ}`,
    keywords: "and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return True try while with yield match case self cls",
  }),
  js: spec({
    comment: String.raw`\/\/[^\n]*|\/\*[\s\S]*?\*\/`,
    string: `${STRING_DQ}|${STRING_SQ}|\`(?:\\\\.|[^\`\\\\])*\``,
    keywords: "async await break case catch class const continue debugger default delete do else export extends false finally for from function if import in instanceof let new null of return static super switch this throw true try typeof undefined var void while with yield interface type enum implements as",
  }),
  shell: spec({
    comment: String.raw`(?<=^|\s)#[^\n]*`,
    string: `${STRING_DQ}|${STRING_SQ}`,
    variable: String.raw`\$\{?[A-Za-z_][\w]*\}?|\$[@#?$!0-9]`,
    keywords: "if then else elif fi for while until do done case esac in function return export local readonly declare set unset source alias exit sudo cd echo printf",
  }),
  c: spec({
    comment: String.raw`\/\/[^\n]*|\/\*[\s\S]*?\*\/`,
    string: `${STRING_DQ}|${STRING_SQ}`,
    keywords: "auto break case catch char class const continue default do double else enum extern false final float for fn func go if impl import int interface let long loop match mod mut namespace new nil null package private protected pub public return self static struct super switch this throw true try type typedef union unsigned use var void volatile while defer chan select string bool",
  }),
  json: spec({ string: STRING_DQ, keywords: "true false null" }),
  css: spec({ comment: String.raw`\/\*[\s\S]*?\*\/`, string: `${STRING_DQ}|${STRING_SQ}`, variable: String.raw`--[\w-]+|#[\da-fA-F]{3,8}\b`, keywords: "important inherit initial none auto" }),
  sql: spec({
    comment: String.raw`--[^\n]*|\/\*[\s\S]*?\*\/`,
    string: STRING_SQ,
    keywords: "SELECT FROM WHERE AND OR NOT INSERT INTO VALUES UPDATE SET DELETE CREATE TABLE INDEX DROP ALTER ADD JOIN LEFT RIGHT INNER OUTER ON AS GROUP BY ORDER HAVING LIMIT OFFSET DISTINCT NULL IS IN LIKE PRIMARY KEY FOREIGN REFERENCES DEFAULT UNIQUE CASE WHEN THEN ELSE END UNION ALL EXISTS",
  }),
  yaml: spec({ comment: String.raw`(?<=^|\s)#[^\n]*`, string: `${STRING_DQ}|${STRING_SQ}`, keywords: "true false null yes no on off" }),
};
const FAMILY = {
  py: "python", python: "python", python3: "python",
  js: "js", jsx: "js", ts: "js", tsx: "js", javascript: "js", typescript: "js", mjs: "js", cjs: "js",
  sh: "shell", bash: "shell", shell: "shell", zsh: "shell", console: "shell", shellsession: "shell",
  c: "c", h: "c", cpp: "c", "c++": "c", cc: "c", cs: "c", java: "c", kotlin: "c", kt: "c", go: "c", rust: "c", rs: "c", swift: "c", php: "c",
  json: "json", jsonc: "json", css: "css", scss: "css", sql: "sql", yaml: "yaml", yml: "yaml", toml: "yaml", ini: "yaml",
};

function highlight(code, language) {
  const family = FAMILY[(language || "").toLowerCase()];
  if (!family || code.length > 80000) return code;
  const { regex, keywords } = SPECS[family];
  const out = [];
  let last = 0;
  regex.lastIndex = 0;
  for (let match = regex.exec(code); match; match = regex.exec(code)) {
    if (!match[0]) { regex.lastIndex += 1; continue; }
    if (match.index > last) out.push(code.slice(last, match.index));
    const text = match[0];
    const end = regex.lastIndex;
    const groups = match.groups;
    let kind = null;
    if (groups.c !== undefined) kind = "tc";
    else if (groups.s !== undefined) kind = family === "json" && /^\s*:/.test(code.slice(end, end + 4)) ? "tf" : "ts";
    else if (groups.v !== undefined) kind = "tn";
    else if (groups.n !== undefined) kind = "tn";
    else if (keywords.has(family === "sql" ? text.toUpperCase() : text)) kind = "tk";
    else if (code[end] === "(") kind = "tf";
    out.push(kind ? <span key={match.index} className={kind}>{text}</span> : text);
    last = end;
  }
  if (last < code.length) out.push(code.slice(last));
  return out;
}

function CodeBlock({ language, children }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try { await navigator.clipboard.writeText(children); setCopied(true); setTimeout(() => setCopied(false), 1800); }
    catch { setCopied(false); }
  }
  return (
    <div className={`codeblock${/^(markdown|md|text|txt|plaintext)$/i.test(language) ? " wrap" : ""}`}>
      <header>
        <span>{language || "code"}</span>
        <button type="button" className="icon-btn sm" aria-label={copied ? "Copied" : "Copy code"} title={copied ? "Copied" : "Copy code"} onClick={copy}>
          <Icon name={copied ? "checkmark" : "doc_on_doc"} />
        </button>
      </header>
      <pre><code>{highlight(children, language)}</code></pre>
    </div>
  );
}

const LIST = /^\s*[-*] /;
const NUMBERED = /^\s*\d+[.)] /;
const HEADING = /^(#{1,4})\s+(.+)$/;
const isTable = lines => lines.length > 1 && /^\|?\s*:?-{3,}/.test(lines[1]);

// One blank-line-separated block. A heading, or text that runs straight into a
// list or table, is split so each part renders as its own element.
function renderBlock(lines, key) {
  if (lines.length > 1 && HEADING.test(lines[0])) {
    return [...renderBlock([lines[0]], `${key}h`), ...renderBlock(lines.slice(1), `${key}r`)];
  }
  for (let i = 1; i < lines.length; i += 1) {
    const rest = lines.slice(i);
    if (rest.every(line => LIST.test(line)) || rest.every(line => NUMBERED.test(line)) || isTable(rest) || HEADING.test(lines[i])) {
      return [...renderBlock(lines.slice(0, i), `${key}a`), ...renderBlock(rest, `${key}b`)];
    }
  }
  if (lines.every(line => LIST.test(line))) return [<ul key={key}>{lines.map((line, l) => <li key={l}>{inline(line.replace(LIST, ""))}</li>)}</ul>];
  if (lines.every(line => NUMBERED.test(line))) {
    const start = parseInt(lines[0], 10);
    return [<ol key={key} start={start > 1 ? start : undefined}>{lines.map((line, l) => <li key={l}>{inline(line.replace(NUMBERED, ""))}</li>)}</ol>];
  }
  if (isTable(lines)) {
    const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(cell => cell.trim());
    return [
      <div className="table-wrap" key={key}>
        <table>
          <thead><tr>{cells(lines[0]).map((cell, c) => <th key={c}>{inline(cell)}</th>)}</tr></thead>
          <tbody>{lines.slice(2).map((line, l) => <tr key={l}>{cells(line).map((cell, c) => <td key={c}>{inline(cell)}</td>)}</tr>)}</tbody>
        </table>
      </div>,
    ];
  }
  return [
    <div className="para" key={key}>
      {lines.map((line, l) => {
        const heading = line.match(HEADING);
        if (heading) { const Tag = `h${heading[1].length + 1}`; return <Tag key={l}>{inline(heading[2])}</Tag>; }
        if (line.startsWith("> ")) return <blockquote key={l}>{inline(line.slice(2))}</blockquote>;
        return <span key={l}>{inline(line)}{l < lines.length - 1 && <br />}</span>;
      })}
    </div>,
  ];
}

function Markdown({ text, className = "", onOpenArtifact, activeArtifact, streaming = false }) {
  const chunks = (text || "").split("```");
  return (
    <div className={`prose ${className}`.trim()}>
      {chunks.map((chunk, index) => {
        if (index % 2) {
          const newline = chunk.indexOf("\n");
          const language = newline >= 0 ? chunk.slice(0, newline).trim() : "";
          const body = newline >= 0 ? chunk.slice(newline + 1).replace(/\n$/, "") : chunk;
          if (isArtifactBlock(language, body)) {
            const kind = artifactKind(language);
            const artifact = { id: `block-${index}`, kind, content: body, title: artifactTitle(kind, body) };
            // A block still streaming has no closing fence yet: it is the last chunk.
            const open = streaming && index === chunks.length - 1;
            return <ArtifactCard key={index} artifact={artifact} onOpen={open ? undefined : onOpenArtifact} streaming={open}
              active={!!activeArtifact && activeArtifact.content === body} />;
          }
          return <CodeBlock key={index} language={language}>{body}</CodeBlock>;
        }
        return chunk.split(/\n\s*\n/).filter(block => block.trim())
          .flatMap((block, b) => renderBlock(block.replace(/^\n+|\n+$/g, "").split("\n"), `${index}-${b}`));
      })}
    </div>
  );
}

export default memo(Markdown);
