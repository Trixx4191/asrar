import { useEffect, useRef, useState } from "react";
import Icon from "../Icon";
import { IconButton, Segmented } from "../ui/Controls";
import { MenuButton, MenuItem, MenuSeparator } from "../ui/Menu";
import { useToast } from "../ui/Toast";
import Markdown from "./Markdown";
import { slug } from "./artifacts";

// The side panel: a document or page from the conversation, shown beside the
// chat to read, edit and export. Edits change this copy, not the reply.

const KIND_ICON = { html: "globe", svg: "photo", markdown: "doc_richtext", text: "doc_text" };
const KIND_LABEL = { html: "Web page", svg: "Image", markdown: "Document", text: "Text" };
const EXTENSION = { html: "html", svg: "svg", markdown: "md", text: "txt" };
const MIME = { html: "text/html", svg: "image/svg+xml", markdown: "text/markdown", text: "text/plain" };

const PRINT_STYLE = `
  body { font: 15px/1.6 -apple-system, "Segoe UI", Inter, Roboto, sans-serif; color: #111; max-width: 720px; margin: 32px auto; padding: 0 24px; }
  h1, h2, h3, h4 { line-height: 1.25; margin: 1.2em 0 .4em; } h1 { font-size: 26px; } h2 { font-size: 21px; } h3 { font-size: 17px; }
  table { border-collapse: collapse; width: 100%; margin: 12px 0; } th, td { border-bottom: 1px solid #ddd; padding: 6px 10px 6px 0; text-align: left; }
  pre { background: #f5f5f7; padding: 12px; border-radius: 8px; white-space: pre-wrap; font: 12.5px/1.5 ui-monospace, monospace; }
  blockquote { border-left: 3px solid #ccc; margin: 8px 0; padding-left: 12px; color: #555; }
  .codeblock header button { display: none; } .codeblock header { font-size: 11px; color: #888; }
`;

function download(text, filename, mime) {
  const url = URL.createObjectURL(new Blob([text], { type: `${mime};charset=utf-8` }));
  const link = Object.assign(document.createElement("a"), { href: url, download: filename });
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function htmlDocument(title, body) {
  const safeTitle = String(title).replace(/[<>&]/g, "");
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${safeTitle}</title><style>${PRINT_STYLE}</style></head><body>${body}</body></html>`;
}

// Print through a hidden frame: the system dialog offers "Save as PDF".
function printDocument(html) {
  const frame = Object.assign(document.createElement("iframe"), { title: "Print" });
  frame.style.cssText = "position:fixed;width:0;height:0;border:0;right:0;bottom:0;";
  frame.setAttribute("sandbox", "allow-modals allow-same-origin");
  document.body.appendChild(frame);
  frame.onload = () => {
    frame.contentWindow.focus();
    frame.contentWindow.print();
    setTimeout(() => frame.remove(), 1000);
  };
  frame.srcdoc = html;
}

export default function ArtifactPanel({ artifact, closing = false, onClose }) {
  const toast = useToast();
  const [source, setSource] = useState(artifact.content);
  const [view, setView] = useState("preview");
  const [editing, setEditing] = useState(false);
  const preview = useRef(null);
  const editor = useRef(null);
  const resizer = useRef(null);
  useEffect(() => { setSource(artifact.content); setView("preview"); setEditing(false); }, [artifact]);
  useEffect(() => { if (editing) editor.current?.focus(); }, [editing]);

  const kind = artifact.kind;
  const changed = source !== artifact.content;
  const filename = artifact.filename || `${slug(artifact.title)}.${EXTENSION[kind] || "txt"}`;
  const base = filename.replace(/\.[^.]+$/, "");
  const showSource = editing || view === "source" || kind === "text";

  function renderedHtml() {
    if (kind === "html") return source;
    if (kind === "svg") return htmlDocument(artifact.title, source);
    return htmlDocument(artifact.title, preview.current?.innerHTML || `<pre>${source.replace(/[<>&]/g, c => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[c]))}</pre>`);
  }

  async function copy() {
    try { await navigator.clipboard.writeText(source); toast("Copied"); }
    catch { toast({ text: "Couldn't copy", tone: "error" }); }
  }

  function exportWord() {
    const body = kind === "html" ? source : renderedHtml().replace(/^[\s\S]*<body>|<\/body>[\s\S]*$/g, "");
    const doc = `<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word"><head><meta charset="utf-8"><title>${String(artifact.title).replace(/[<>&]/g, "")}</title><style>${PRINT_STYLE}</style></head><body>${body}</body></html>`;
    download(doc, `${base}.doc`, "application/msword");
  }

  // Drag the left edge to resize; the width is kept for next time.
  function startResize(event) {
    event.preventDefault();
    const page = resizer.current?.closest(".chat-page");
    if (!page) return;
    const total = page.getBoundingClientRect();
    const move = moveEvent => {
      const width = Math.min(Math.max(total.right - moveEvent.clientX, 340), total.width - 360);
      page.style.setProperty("--panel-w", `${width}px`);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      document.body.classList.remove("resizing");
      const width = page.style.getPropertyValue("--panel-w");
      if (width) localStorage.setItem("asrar_panel_width", width);
    };
    document.body.classList.add("resizing");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }

  return (
    <aside className={`artifact-panel${closing ? " closing" : ""}`} aria-label={`${KIND_LABEL[kind] || "Document"}: ${artifact.title}`}>
      <div className="panel-resizer" ref={resizer} onPointerDown={startResize} role="separator" aria-orientation="vertical" aria-label="Resize panel" />
      <header className="panel-head">
        <span className="panel-kind"><Icon name={KIND_ICON[kind] || "doc_text"} /></span>
        <div className="panel-title">
          <b title={artifact.title}>{artifact.title}</b>
          <small>{KIND_LABEL[kind] || "Document"}{changed ? " · edited" : ""}</small>
        </div>
        {kind !== "text" && !editing && (
          <Segmented className="panel-view" label="View" value={view} onChange={setView}
            options={[{ value: "preview", label: "Preview" }, { value: "source", label: kind === "markdown" ? "Markdown" : "Code" }]} />
        )}
        <IconButton icon={editing ? "checkmark" : "pencil"} label={editing ? "Done editing" : "Edit"} active={editing}
          onClick={() => setEditing(value => !value)} />
        <IconButton icon="doc_on_doc" label="Copy" onClick={copy} />
        <MenuButton className="icon-btn" label="Download or export" menu={() => <>
          <MenuItem icon="arrow_down_doc" onSelect={() => download(source, filename, MIME[kind] || "text/plain")}>Download {filename}</MenuItem>
          <MenuSeparator />
          <MenuItem icon="printer" onSelect={() => printDocument(renderedHtml())}>Print or save as PDF</MenuItem>
          {kind !== "svg" && <MenuItem icon="doc_richtext" onSelect={exportWord}>Export for Word (.doc)</MenuItem>}
          {kind === "markdown" && <MenuItem icon="globe" onSelect={() => download(renderedHtml(), `${base}.html`, "text/html")}>Export as web page</MenuItem>}
          {changed && <>
            <MenuSeparator />
            <MenuItem icon="arrow_uturn_left" onSelect={() => setSource(artifact.content)}>Discard edits</MenuItem>
          </>}
        </>}>
          <Icon name="square_arrow_up" />
        </MenuButton>
        <IconButton icon="xmark" label="Close panel" onClick={onClose} />
      </header>

      <div className={`panel-body kind-${kind}${showSource ? " source" : ""}`}>
        {showSource && (
          <textarea ref={editor} className="panel-source selectable" value={source} readOnly={!editing} spellCheck={kind !== "html" && kind !== "svg"}
            aria-label="Source" onChange={event => setSource(event.target.value)} />
        )}
        {(kind === "html" || kind === "svg") && !showSource && (
          <iframe className="panel-frame" title={artifact.title} sandbox="allow-scripts allow-forms allow-popups"
            srcDoc={kind === "svg" ? htmlDocument(artifact.title, source).replace("<style>", "<style>body{display:grid;place-items:center;min-height:90vh;margin:0}svg{max-width:100%;height:auto}") : source} />
        )}
        {kind === "markdown" && (
          <div className="panel-doc selectable" ref={preview} hidden={showSource}><Markdown text={source} /></div>
        )}
      </div>
    </aside>
  );
}
