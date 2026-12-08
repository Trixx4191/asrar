"""Fast syntax checks after the agent edits a file.

Problems are reported back in the same tool result, so a broken edit is
fixed in the next round instead of being discovered by a later test run.
Only problems are reported; a clean check adds nothing to the context.

Checks (each skipped when its tool is missing):
  .py            compile(); ruff (syntax and undefined names) when installed
  .json          json parser
  .js .mjs .cjs  node --check
  .sh .bash      bash -n
  .yaml .yml     PyYAML when installed
  .toml          tomllib
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tomllib
from pathlib import Path

CHECK_TIMEOUT = 15
MAX_REPORT_CHARS = 1500


async def _run(*argv: str) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=CHECK_TIMEOUT)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return 0, ""  # a slow checker is not evidence of a problem
    return process.returncode, output.decode("utf-8", errors="replace").strip()


def _python(path: Path, text: str) -> str:
    try:
        compile(text, str(path), "exec", dont_inherit=True)
    except SyntaxError as error:
        where = f"line {error.lineno}" + (f", column {error.offset}" if error.offset else "")
        source = (error.text or "").rstrip()
        return f"{where}: {error.msg} (SyntaxError)" + (f"\n    {source}" if source else "")
    except ValueError as error:  # null bytes
        return str(error)
    return ""


def _json(text: str) -> str:
    try:
        json.loads(text)
    except json.JSONDecodeError as error:
        return f"line {error.lineno}, column {error.colno}: {error.msg} (invalid JSON)"
    return ""


def _yaml(text: str) -> str:
    try:
        import yaml
    except ImportError:
        return ""
    try:
        list(yaml.safe_load_all(text))
    except yaml.YAMLError as error:
        return f"{error} (invalid YAML)".replace("\n", " ")[:400]
    return ""


def _toml(text: str) -> str:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return f"{error} (invalid TOML)"
    return ""


async def check_file(path: str | Path) -> str:
    """Return a short problem report for ``path``, or "" when it looks fine."""
    path = Path(path)
    suffix = path.suffix.lower()
    if not path.is_file() or path.stat().st_size > 2_000_000:
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return ""
    problems = []
    if suffix in {".py", ".pyi"}:
        problems.append(await asyncio.to_thread(_python, path, text))
        if not problems[-1] and shutil.which("ruff"):
            code, output = await _run("ruff", "check", "--quiet", "--no-cache", "--output-format", "concise",
                                      "--select", "E9,F63,F7,F82", str(path))
            if code and output:
                problems.append(output.replace(str(path) + ":", "line "))
    elif suffix == ".json":
        problems.append(_json(text))
    elif suffix in {".js", ".mjs", ".cjs"} and shutil.which("node"):
        code, output = await _run("node", "--check", str(path))
        if code:
            problems.append(output)
    elif suffix in {".sh", ".bash"} and shutil.which("bash"):
        code, output = await _run("bash", "-n", str(path))
        if code:
            problems.append(output.replace(str(path) + ": ", ""))
    elif suffix in {".yaml", ".yml"}:
        problems.append(_yaml(text))
    elif suffix == ".toml":
        problems.append(_toml(text))
    report = "\n".join(problem for problem in problems if problem).strip()
    return report[:MAX_REPORT_CHARS]


async def report(paths: list[str]) -> str:
    """Diagnostics block for every edited file that has a problem."""
    unique = list(dict.fromkeys(str(path) for path in paths))[:10]
    results = await asyncio.gather(*(check_file(path) for path in unique), return_exceptions=True)
    blocks = [f"{path}:\n{result}" for path, result in zip(unique, results)
              if isinstance(result, str) and result]
    if not blocks:
        return ""
    return ("\n\n⚠ Diagnostics found problems in the edited file(s); fix them before continuing:\n"
            + "\n".join(blocks))
