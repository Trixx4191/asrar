import Icon from "../Icon";

const KIND_ICON = { html: "globe", svg: "photo", markdown: "doc_richtext", text: "doc_text" };
const KIND_LABEL = { html: "Web page", svg: "Image", markdown: "Document", text: "Text" };

// A document or page in a reply; clicking opens it in the side panel.
export default function ArtifactCard({ artifact, onOpen, active = false, streaming = false }) {
  const label = artifact.filename ? `${KIND_LABEL[artifact.kind] || "File"} · ${artifact.filename}` : KIND_LABEL[artifact.kind] || "Document";
  return (
    <button type="button" className={`artifact-card${active ? " active" : ""}`} onClick={() => onOpen?.(artifact)}
      disabled={!onOpen} aria-label={`Open ${artifact.title} in the side panel`}>
      <span className="artifact-icon"><Icon name={KIND_ICON[artifact.kind] || "doc_text"} /></span>
      <span className="artifact-text">
        <b>{artifact.title}</b>
        <small className={streaming ? "shimmer" : undefined}>{streaming ? "Writing…" : label}</small>
      </span>
      {onOpen && <span className="artifact-open">Open<Icon name="sidebar_right" /></span>}
    </button>
  );
}
