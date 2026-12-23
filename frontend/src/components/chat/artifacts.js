// Documents and pages in a reply, shown as cards that open in the side panel:
// fenced ```markdown / ```html / ```svg blocks, and files the agent wrote
// with a document-like extension.

const DOC_LANGS = { markdown: "markdown", md: "markdown", document: "markdown", doc: "markdown", html: "html", htm: "html", svg: "svg" };
const FILE_KINDS = { md: "markdown", markdown: "markdown", txt: "text", html: "html", htm: "html", svg: "svg", csv: "text" };
const WRITE_TOOLS = new Set(["write_file", "Write"]);
const MIN_DOC_CHARS = 280; // shorter markdown blocks stay inline

export function artifactKind(language) {
  return DOC_LANGS[(language || "").trim().toLowerCase()] || null;
}

export function artifactTitle(kind, content, fallback) {
  if (kind === "html") {
    const title = content.match(/<title[^>]*>([^<]{1,120})<\/title>/i)?.[1] || content.match(/<h1[^>]*>([^<]{1,120})<\/h1>/i)?.[1];
    if (title) return title.trim();
  }
  if (kind === "markdown" || kind === "text") {
    const heading = content.match(/^\s*#{1,3}\s+(.{1,120})$/m)?.[1];
    if (heading) return heading.replace(/[*_`]/g, "").trim();
  }
  return fallback || (kind === "html" ? "Web page" : kind === "svg" ? "Image" : "Document");
}

// Whether a fenced block should be a card rather than inline code.
export function isArtifactBlock(language, body) {
  const kind = artifactKind(language);
  if (!kind) return false;
  if (kind === "markdown") return body.length >= MIN_DOC_CHARS;
  if (kind === "html") return /<(html|body|!doctype|div|section|main|h1|style)\b/i.test(body);
  return /<svg\b/i.test(body);
}

export function blockArtifacts(text) {
  const found = [];
  (text || "").split("```").forEach((chunk, index) => {
    if (!(index % 2)) return;
    const newline = chunk.indexOf("\n");
    const language = newline >= 0 ? chunk.slice(0, newline).trim() : "";
    const body = newline >= 0 ? chunk.slice(newline + 1).replace(/\n$/, "") : chunk;
    if (!isArtifactBlock(language, body)) return;
    const kind = artifactKind(language);
    found.push({ id: `block-${index}`, kind, content: body, title: artifactTitle(kind, body) });
  });
  return found;
}

export function fileArtifacts(calls) {
  return (calls || []).filter(call => WRITE_TOOLS.has(call.name) && call.success !== false
    && typeof call.args?.content === "string" && call.args.content.trim())
    .map((call, index) => {
      const path = String(call.args.path || call.args.file_path || "");
      const filename = path.split(/[\\/]/).pop() || "file";
      const kind = FILE_KINDS[filename.split(".").pop().toLowerCase()];
      if (!kind) return null;
      return { id: `file-${index}-${path}`, kind, content: call.args.content, title: artifactTitle(kind, call.args.content, filename), filename, path };
    }).filter(Boolean);
}

// A file the reply also shows in a fenced block is listed once, as the block.
export function messageArtifacts(msg) {
  const blocks = blockArtifacts(msg?.content);
  const shown = new Set(blocks.map(item => item.content.trim()));
  return [...fileArtifacts(msg?.toolCalls).filter(item => !shown.has(item.content.trim())), ...blocks];
}

export function slug(title) {
  return (title || "document").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "document";
}
