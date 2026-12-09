// Unified diffs: split into files, counted, and drawn line by line.

function lineClass(line) {
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff ") || line.startsWith("index ")) return "meta";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  return "ctx";
}

export function countChanges(text) {
  let added = 0;
  let removed = 0;
  for (const line of (text || "").split("\n")) {
    if (line.startsWith("+") && !line.startsWith("+++")) added += 1;
    else if (line.startsWith("-") && !line.startsWith("---")) removed += 1;
  }
  return { added, removed };
}

// Turn the diffs a turn reported into one entry per file.
export function diffFiles(diffs) {
  const files = [];
  for (const entry of diffs || []) {
    const text = entry.diff || "";
    const parts = text.split(/^(?=diff --git )/m).filter(part => part.trim());
    if (parts.length > 1 || /^diff --git /.test(text)) {
      for (const part of parts) {
        const header = part.match(/^diff --git a\/(.+?) b\/(.+)$/m);
        const plus = part.match(/^\+\+\+ (?:b\/)?(.+)$/m);
        const path = (header?.[2] || plus?.[1] || entry.path || "Changes").trim();
        files.push({ path, diff: part.replace(/\n$/, ""), ...countChanges(part) });
      }
    } else {
      files.push({ path: entry.path || "Changes", diff: text, ...countChanges(text) });
    }
  }
  return files;
}

export default function DiffView({ text, className = "" }) {
  const lines = (text || "").replace(/\n$/, "").split("\n");
  return (
    <div className={`diff ${className}`.trim()} role="figure" aria-label="Changes">
      {lines.map((line, index) => <div key={index} className={lineClass(line)}>{line || " "}</div>)}
    </div>
  );
}
