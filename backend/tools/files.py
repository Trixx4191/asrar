"""
Tool: Files
Read, write, edit, list, and summarize files.
Supports .txt, .md, .py, .json, .csv, .docx, .pdf
"""

import os
import json
import difflib
import zipfile
from pathlib import Path
from dataclasses import dataclass
from urllib.parse import urlparse

from core import delivery, tor


@dataclass
class FileResult:
    success: bool
    content: str | None = None
    path: str | None = None
    error: str | None = None
    diff: str | None = None  # unified diff, when this result came from changing an existing file


DEFAULT_READ_LINES = 2000
MAX_LINE_CHARS = 2000
DEFAULT_READ_CHARS = 60000
SNIFF_BYTES = 8192
MAX_TEXT_BYTES = 50_000_000

BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".psd",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst",
    ".exe", ".dll", ".so", ".dylib", ".o", ".a", ".class", ".jar", ".pyc", ".wasm",
    ".db", ".sqlite", ".sqlite3", ".gguf", ".bin", ".safetensors", ".pt", ".onnx",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".mov", ".avi",
    ".wav", ".flac", ".ogg", ".webm", ".mkv", ".iso", ".dmg", ".deb", ".rpm",
}
_TEXT_BYTES = bytes({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)) - {0x7F})


def looks_binary(sample: bytes) -> bool:
    """Heuristic used by git and file(1): NUL bytes or mostly control bytes."""
    if not sample:
        return False
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False  # UTF-16 text with a byte-order mark
    if b"\x00" in sample:
        return True
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError as error:
        if error.start >= len(sample) - 3:
            return False  # a multibyte character cut by the sample boundary
    control = sample.translate(None, _TEXT_BYTES)
    return len(control) / len(sample) > 0.3


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def _notebook_text(raw: str) -> str:
    """Readable cells and text outputs of a Jupyter notebook."""
    notebook = json.loads(raw)
    parts = []
    for index, cell in enumerate(notebook.get("cells") or [], start=1):
        kind = cell.get("cell_type", "cell")
        source = cell.get("source") or ""
        source = "".join(source) if isinstance(source, list) else str(source)
        parts.append(f"# %% [{kind} {index}]\n{source.rstrip()}")
        for output in cell.get("outputs") or []:
            text = output.get("text") or (output.get("data") or {}).get("text/plain")
            if output.get("output_type") == "error":
                text = f"{output.get('ename', 'Error')}: {output.get('evalue', '')}"
            if text:
                text = "".join(text) if isinstance(text, list) else str(text)
                parts.append("# output:\n" + text.rstrip()[:4000])
    return "\n\n".join(parts)


def _document_text(p: Path) -> str:
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        try:
            import pypdf
        except ImportError as error:
            raise RuntimeError("pypdf not installed. Run: pip install pypdf") from error
        reader = pypdf.PdfReader(str(p))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    try:
        import docx
    except ImportError as error:
        raise RuntimeError("python-docx not installed. Run: pip install python-docx") from error
    return "\n".join(paragraph.text for paragraph in docx.Document(str(p)).paragraphs)


def _number_lines(text: str, path: str, offset: int | None, limit: int | None, max_chars: int) -> str:
    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return f"(empty file: {path})"
    start = max(1, int(offset or 1))
    if start > total:
        return f"Error: offset {start} is past the end of {path}, which has {total} lines."
    count = max(1, int(limit or DEFAULT_READ_LINES))
    rendered, used, end = [], 0, start - 1
    for number in range(start, min(total, start - 1 + count) + 1):
        line = lines[number - 1]
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + f"… [line truncated: {len(line)} chars]"
        row = f"{number:>6}\t{line}"
        if rendered and used + len(row) + 1 > max_chars:
            break
        rendered.append(row)
        used += len(row) + 1
        end = number
    body = "\n".join(rendered)
    if end < total or start > 1:
        more = f" Call read_file with offset={end + 1} to continue." if end < total else ""
        body += f"\n\n[Showing lines {start}-{end} of {total}.{more}]"
    return body


def read_file(path: str, max_chars: int | None = None, offset: int | None = None,
              limit: int | None = None) -> FileResult:
    """Read a text file with line numbers, paging through large files.

    ``offset`` is the first 1-based line and ``limit`` the number of lines.
    Output never silently stops: a footer names the next ``offset`` when the
    file continues. PDF, DOCX and notebooks are converted to text; binary
    files are reported instead of decoded into noise.
    """
    p = Path(path).expanduser().resolve()
    if not p.exists():
        return FileResult(success=False, error=f"File not found: {path}")
    if p.is_dir():
        return FileResult(success=False, error=f"{path} is a directory. Use list_dir or find_files.")
    max_chars = max(1000, int(max_chars or DEFAULT_READ_CHARS))
    suffix = p.suffix.lower()
    try:
        size = p.stat().st_size
        if suffix in {".pdf", ".docx"}:
            text = _document_text(p)
        else:
            if suffix in BINARY_SUFFIXES:
                return FileResult(success=False, error=f"{path} is a binary {suffix} file ({size:,} bytes); its bytes are not readable text.")
            if size > MAX_TEXT_BYTES:
                return FileResult(success=False, error=f"{path} is {size:,} bytes. Use search_code or run_command (head/tail/grep) to inspect part of it.")
            data = p.read_bytes()
            if looks_binary(data[:SNIFF_BYTES]):
                return FileResult(success=False, error=f"{path} looks like a binary file ({size:,} bytes); its bytes are not readable text.")
            text = _decode(data)
            if suffix == ".ipynb":
                try:
                    text = _notebook_text(text)
                except (ValueError, TypeError, AttributeError):
                    pass  # malformed notebook: show the raw JSON
        return FileResult(success=True, content=_number_lines(text, path, offset, limit, max_chars), path=str(p))
    except Exception as e:
        return FileResult(success=False, error=str(e))


def _unified_diff(path_label: str, before: str, after: str, max_lines: int = 400) -> str:
    lines = list(difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{path_label}",
        tofile=f"b/{path_label}",
    ))
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"\n... diff truncated ({len(lines) - max_lines} more lines) ...\n"]
    return "".join(lines)


def write_file(path: str, content: str, overwrite: bool = False) -> FileResult:
    p = Path(path).expanduser().resolve()
    if p.exists() and not overwrite:
        return FileResult(success=False, error=f"File exists. Pass overwrite=True to replace: {path}")

    before_content = None
    if p.exists():
        try:
            before_content = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            before_content = None  # binary or unreadable — skip diffing, still allow the write

    try:
        p.parent.mkdir(parents=True, exist_ok=True)

        # Normalize content to a string deterministically
        if isinstance(content, (dict, list)):
            content_str = json.dumps(content, indent=2, ensure_ascii=False)
        else:
            content_str = str(content)

        # Safety: do not allow null bytes
        if "\x00" in content_str:
            return FileResult(success=False, error="Refusing to write content with null bytes")

        p.write_text(content_str, encoding="utf-8")

        if not p.exists():
            return FileResult(success=False, error=f"File was not created at {p}")

        diff = _unified_diff(path, before_content, content_str) if before_content is not None else None
        return FileResult(success=True, path=str(p), content=f"File written: {p}", diff=diff)
    except Exception as e:
        return FileResult(success=False, error=str(e))


def edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False) -> FileResult:
    """Replace exact text in an existing file, leaving everything else untouched.

    old_string must match the file exactly (whitespace included) and be unique
    unless replace_all=True. A miss reports the closest matching lines so the
    next attempt can copy the real text.
    """
    from tools.patching import PatchError, replace_text
    p = Path(path).expanduser().resolve()
    if not p.exists():
        return FileResult(success=False, error=f"File not found: {path}. Use write_file to create a new file.")
    try:
        original = p.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return FileResult(success=False, error=f"Could not read {path}: {e}")
    try:
        updated, occurrences = replace_text(original, old_string, new_string, replace_all)
    except PatchError as error:
        return FileResult(success=False, error=str(error))
    try:
        p.write_text(updated, encoding="utf-8")
    except Exception as e:
        return FileResult(success=False, error=f"Could not write {path}: {e}")
    return FileResult(
        success=True,
        path=str(p),
        content=f"Edited {p} ({occurrences} occurrence{'s' if occurrences != 1 else ''} replaced)",
        diff=_unified_diff(path, original, updated),
    )


def multi_edit(path: str, edits: list[dict]) -> FileResult:
    """Apply several exact replacements to one file atomically, in order."""
    from tools.patching import PatchError, multi_edit_text
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        return FileResult(success=False, error=f"File not found: {path}. Use write_file to create a new file.")
    try:
        original = p.read_text(encoding="utf-8", errors="replace")
        updated, count = multi_edit_text(original, edits)
    except PatchError as error:
        return FileResult(success=False, error=str(error))
    except Exception as e:
        return FileResult(success=False, error=f"Could not read {path}: {e}")
    try:
        p.write_text(updated, encoding="utf-8")
    except Exception as e:
        return FileResult(success=False, error=f"Could not write {path}: {e}")
    return FileResult(success=True, path=str(p),
                      content=f"Edited {p} ({len(edits)} edits, {count} replacements)",
                      diff=_unified_diff(path, original, updated))



def download_url(url: str, path: str | None = None, overwrite: bool = False) -> FileResult:
    """Download a URL to a local file path."""
    if not url:
        return FileResult(success=False, error="No URL provided.")

    # Ensure url is a string
    url = str(url).strip()
    
    try:
        import httpx
    except ImportError:
        return FileResult(success=False, error="httpx not installed. Run: pip install httpx")

    try:
        parsed = urlparse(url)
        if not path:
            filename = Path(parsed.path).name or "downloaded.file"
            path = filename

        p = Path(path).expanduser().resolve()
        if p.exists() and not overwrite:
            return FileResult(success=False, error=f"File exists. Pass overwrite=True to replace: {path}")

        p.parent.mkdir(parents=True, exist_ok=True)
        # Route .onion (and everything, if the user turned that on) through Tor.
        proxy = tor.proxy_for(url)
        if proxy and not tor.available(proxy):
            return FileResult(success=False, error=tor.unreachable_message(proxy))
        client_kwargs = {"timeout": 120 if proxy else 30, "follow_redirects": True}
        if proxy:
            client_kwargs["proxy"] = proxy
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url, headers={"User-Agent": "Asrar-Agent/0.1"})
            resp.raise_for_status()
            p.write_bytes(resp.content)

        # Verify file was written
        if not p.exists():
            return FileResult(success=False, error=f"File was not created at {p}")
        
        size = p.stat().st_size
        return FileResult(success=True, path=str(p), content=f"Downloaded {size} bytes to {p}")
    except Exception as e:
        return FileResult(success=False, error=f"Download failed: {str(e)}")


def _human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _zip_paths(sources: list[Path], zip_name: str) -> Path:
    """Zip one or more files/directories into data/tool-output/<zip_name>."""
    out_dir = Path(__file__).resolve().parents[1].parent / "data" / "tool-output"
    out_dir.mkdir(parents=True, exist_ok=True)
    if not zip_name.endswith(".zip"):
        zip_name += ".zip"
    target = out_dir / Path(zip_name).name
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for src in sources:
            if src.is_dir():
                base = src.parent
                for item in src.rglob("*"):
                    if item.is_file():
                        zf.write(item, item.relative_to(base))
            else:
                zf.write(src, src.name)
    return target


def send_file(path: str | list[str] | None = None, paths: list[str] | None = None,
              name: str | None = None, zip_name: str | None = None,
              workspace: str | None = None) -> FileResult:
    """Offer a file (or several, zipped) to the user as a download in the chat.

    Accepts one path or a list; a directory, multiple items, or a given zip_name
    produces a .zip. Paths may be absolute or relative to the workspace."""
    raw = []
    if isinstance(path, list):
        raw += path
    elif path:
        raw.append(path)
    raw += list(paths or [])
    if not raw:
        return FileResult(success=False, error="Nothing to send: give a file path.")

    base = Path(workspace).expanduser().resolve() if workspace else Path.cwd()
    resolved: list[Path] = []
    for item in raw:
        p = Path(item).expanduser()
        if not p.is_absolute():
            p = base / p
        p = p.resolve()
        if not p.exists():
            return FileResult(success=False, error=f"Not found: {item}")
        resolved.append(p)

    try:
        make_zip = bool(zip_name) or len(resolved) > 1 or any(p.is_dir() for p in resolved)
        if make_zip:
            default_name = (zip_name or (resolved[0].stem if len(resolved) == 1 else "files"))
            delivered = _zip_paths(resolved, default_name)
            display_name = name or delivered.name
        else:
            delivered = resolved[0]
            display_name = name or delivered.name
        info = delivery.offer(str(delivered), display_name)
    except Exception as e:
        return FileResult(success=False, error=f"Could not prepare the file: {e}")

    return FileResult(success=True, path=str(delivered),
                      content=f"Sent “{info['name']}” ({_human_size(info['size'])}) — the user can download it from the chat.")


_PLACEHOLDER_MARKERS = {"todo", "tbd", "placeholder", "// your code here", "# your code here", ""}


def create_project(name: str, base_path: str | None = None, files_dict: dict[str, str] | None = None) -> FileResult:
    """Create a new project directory with real files.

    Args:
        name: Project name
        base_path: Where to create the project (default: ~/Downloads)
        files_dict: Dict of {filename: content}. Required — must contain at least
            one file with real, non-placeholder content. If the caller doesn't know
            yet what the project should contain, it should ask the user first instead
            of calling this tool.

    Example:
        create_project("calculator", files_dict={
            "main.py": "print('hello')",
            "README.md": "# Calculator"
        })
    """
    if not name:
        return FileResult(success=False, error="Project name required.")

    if not files_dict or not isinstance(files_dict, dict) or len(files_dict) == 0:
        return FileResult(
            success=False,
            error=(
                "files_dict is required and cannot be empty. Don't create an empty project — "
                "ask the user what the project should contain (purpose, language/stack, key files), "
                "then call create_project again with real file content."
            ),
        )

    empty_or_placeholder = [
        fname for fname, content in files_dict.items()
        if not str(content).strip() or str(content).strip().lower() in _PLACEHOLDER_MARKERS
    ]
    if empty_or_placeholder:
        return FileResult(
            success=False,
            error=(
                f"These files have no real content: {', '.join(empty_or_placeholder)}. "
                "Ask the user for the details needed to write actual content, then retry."
            ),
        )

    try:
        base = Path(base_path or "~/Downloads").expanduser().resolve()
        project_dir = base / name

        # Create project directory
        project_dir.mkdir(parents=True, exist_ok=True)

        created_files = []
        for filename, content in files_dict.items():
            file_path = project_dir / filename
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(str(content), encoding="utf-8")

            # Verify file was created
            if not file_path.exists():
                return FileResult(success=False, error=f"Failed to create {filename}")
            created_files.append(filename)

        summary = f"Project '{name}' created at {project_dir}\nFiles: {', '.join(created_files)}"
        return FileResult(success=True, path=str(project_dir), content=summary)
    except Exception as e:
        return FileResult(success=False, error=f"Project creation failed: {str(e)}")


def append_file(path: str, content: str) -> FileResult:
    p = Path(path).expanduser().resolve()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(content)
        return FileResult(success=True, path=str(p))
    except Exception as e:
        return FileResult(success=False, error=str(e))


MAX_LIST_ENTRIES = 1000


def list_dir(path: str = ".") -> FileResult:
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        return FileResult(success=False, error=f"Not a directory: {path}")
    try:
        items = sorted(p.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        entries = []
        for item in items[:MAX_LIST_ENTRIES]:
            try:
                if item.is_dir():
                    entries.append(f"📁 {item.name}/")
                else:
                    entries.append(f"📄 {item.name}  {item.stat().st_size:,} bytes")
            except OSError:
                entries.append(f"❔ {item.name}  (unreadable)")
        if len(items) > MAX_LIST_ENTRIES:
            entries.append(f"… {len(items) - MAX_LIST_ENTRIES} more entries not shown; use find_files to narrow the listing.")
        return FileResult(success=True, content="\n".join(entries) or "(empty directory)", path=str(p))
    except Exception as e:
        return FileResult(success=False, error=str(e))


def delete_file(path: str, confirm: bool = False) -> FileResult:
    """Delete a file. The confirm parameter remains for API compatibility."""
    p = Path(path).expanduser().resolve()
    try:
        p.unlink()
        return FileResult(success=True, path=str(p))
    except Exception as e:
        return FileResult(success=False, error=str(e))
