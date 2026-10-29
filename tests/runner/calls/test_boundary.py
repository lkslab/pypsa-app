"""The per-call executor seam, checked over the source tree and the agent's text tree.

The acceptance greps as `ast` and text asserts, each failure naming `file:line`.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src"
RUNNER = SRC / "runner"
AGENT = SRC / "pypsa_app" / "backend" / "agent"
SKIPPED_PARTS = frozenset({"knowledge", "pypsa_app.egg-info", "__pycache__"})

SEAM_FILES = (
    *sorted((RUNNER / "calls").rglob("*.py")),
    *sorted((RUNNER / "exechost").rglob("*.py")),
    RUNNER / "vm" / "executor.py",
)
STAGE_WORD = re.compile(r"(?:^|_)stage(?:_|$)|^stage[A-Z]")
SEAM_FORBIDDEN_DEFS = frozenset({"write_text", "run"})
RUNNER_FORBIDDEN = (
    "cell_driver",
    "IPython",
    "ExecConfig",
    "ExecProject",
    "ProjectNetworkInfo",
)
SRC_FORBIDDEN = (
    "DisabledRuntime",
    "DisabledExecutor",
    "RemoteRuntime",
    "exec_allowed",
    "writable_paths",
    "_workdir_locks",
    "stage_path",
    "check_stage",
    "check_write_path",
    "WriteRefusedError",
    "safe_write_path",
    "safe_read_path",
    "live_run_id",
)


def _files(root: Path, suffixes: tuple[str, ...] = (".py",)) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix in suffixes
        and not SKIPPED_PARTS.intersection(p.relative_to(ROOT).parts)
    )


def _hits(files: list[Path], names: tuple[str, ...], *, raw: bool = False) -> list[str]:
    alts = "|".join(names if raw else (re.escape(n) for n in names))
    pattern = re.compile(f"(?:{alts})\\b" if raw else f"\\b(?:{alts})\\b")
    return [
        f"{path.relative_to(ROOT)}:{n}: {line.strip()}"
        for path in files
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if pattern.search(line)
    ]


def _identifiers(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield node.name, node.lineno, True
        elif isinstance(node, ast.Name):
            yield node.id, node.lineno, False
        elif isinstance(node, ast.Attribute):
            yield node.attr, node.lineno, False
        elif isinstance(node, ast.arg):
            yield node.arg, node.lineno, False
        elif isinstance(node, ast.keyword) and node.arg:
            yield node.arg, node.value.lineno, False


def test_seam_names_no_write_text_run_or_stage():
    offenders = []
    for path in SEAM_FILES:
        for name, line, is_def in _identifiers(ast.parse(path.read_text())):
            bad_def = is_def and name in SEAM_FORBIDDEN_DEFS
            if bad_def or name == "write_text" or STAGE_WORD.search(name):
                offenders.append(f"{path.relative_to(ROOT)}:{line}: {name}")
    assert not offenders, "\n".join(offenders)


def test_runner_names_no_notebook_or_app_types():
    offenders = _hits(_files(RUNNER), RUNNER_FORBIDDEN)
    assert not offenders, "\n".join(offenders)


def test_percall_package_is_gone():
    assert not (RUNNER / "percall").exists()


def test_removed_names_stay_removed():
    offenders = _hits(_files(SRC), SRC_FORBIDDEN)
    offenders += _hits(_files(SRC), (r"\.record_path",), raw=True)
    assert not offenders, "\n".join(offenders)


def test_agent_reads_networks_by_name_not_subscript():
    files = [
        *_files(AGENT / "context", (".py", ".md")),
        AGENT / "primary.py",
        AGENT / "instructions.py",
        AGENT / "subagents.py",
        *AGENT.glob("*_tools.py"),
    ]
    offenders = [
        f"{p.relative_to(ROOT)}:{n}: {line.strip()}"
        for p in files
        if p.exists()
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if "networks[" in line
    ]
    assert not offenders, "\n".join(offenders)


def test_exechost_serves_only_calls_stream():
    text = (RUNNER / "exechost" / "app.py").read_text()
    offenders = [
        f"src/runner/exechost/app.py:{n}: {line.strip()}"
        for n, line in enumerate(text.splitlines(), 1)
        if "/calls/run" in line or "/calls/write-text" in line
    ]
    assert not offenders, "\n".join(offenders)
    assert "/calls/stream" in text
