"""Generate docs/architecture.md from module docstrings and feature-barrel comments.

Walks `src/pypsa_app`, `src/agent` and `src/snakedispatch` (skipping
`src/pypsa_app/knowledge`, `src/pypsa_app/backend/alembic` and any
`__pycache__`) and renders one section per directory listing each module's
first docstring paragraph, then walks `frontend/app/src/features` and
renders one bullet per feature barrel's leading `/** ... */` comment. Every
non-`__init__` Python module under the three roots, and every feature
barrel, must carry the text this reads from, or generation raises
`MissingDocstringError` naming the offending path, so this doubles as a
docstring/barrel-comment freshness check.
"""

import ast
import logging
import os
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

PY_ROOTS = ["src/pypsa_app", "src/agent", "src/snakedispatch"]
SKIP_DIR_PREFIXES = ("src/pypsa_app/knowledge", "src/pypsa_app/backend/alembic")
FEATURES_ROOT = "frontend/app/src/features"

REGEN_NOTE = (
    "Generated from module docstrings and feature-barrel comments; "
    "regenerate with `uv run python scripts/generate_architecture_docs.py`."
)

_BLOCK_COMMENT_RE = re.compile(r"\A/\*\*(.*?)\*/", re.DOTALL)
_COMMENT_LINE_RE = re.compile(r"^\s*\*\s?")


class MissingDocstringError(Exception):
    """A module or feature barrel required to document itself lacks the text."""


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _first_paragraph(docstring: str) -> str:
    return _collapse(docstring.strip().split("\n\n", 1)[0])


def _module_doc(path: Path) -> str | None:
    """First docstring paragraph of a Python module, or None when it has none."""
    tree = ast.parse(path.read_text())
    doc = ast.get_docstring(tree)
    return _first_paragraph(doc) if doc else None


def _is_skipped(rel_dir: str) -> bool:
    return any(
        rel_dir == prefix or rel_dir.startswith(prefix + "/")
        for prefix in SKIP_DIR_PREFIXES
    )


def _module_dirs(root: Path, py_root: str) -> list[Path]:
    """Directories under py_root holding at least one non-init module, sorted."""
    result = []
    for dirpath, dirnames, filenames in os.walk(root / py_root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if _is_skipped(rel_dir):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        if any(f.endswith(".py") and f != "__init__.py" for f in filenames):
            result.append(Path(dirpath))
    return sorted(result)


def _py_section(root: Path, py_root: str) -> list[str]:
    lines = [f"## {py_root}", ""]
    for directory in _module_dirs(root, py_root):
        rel_dir = directory.relative_to(root).as_posix()
        lines.append(f"### {rel_dir}")
        lines.append("")
        init = directory / "__init__.py"
        if init.exists():
            intro = _module_doc(init)
            if intro:
                lines.append(intro)
                lines.append("")
        modules = sorted(
            p
            for p in directory.iterdir()
            if p.suffix == ".py" and p.name != "__init__.py"
        )
        for module in modules:
            doc = _module_doc(module)
            if doc is None:
                rel_module = module.relative_to(root).as_posix()
                msg = f"{rel_module} has no module docstring"
                raise MissingDocstringError(msg)
            lines.append(f"- `{module.name}`: {doc}")
        lines.append("")
    return lines


def _feature_comment(index: Path, root: Path) -> str:
    """Leading `/** ... */` comment of a feature barrel, collapsed to one line."""
    match = _BLOCK_COMMENT_RE.match(index.read_text().lstrip())
    if not match:
        rel_index = index.relative_to(root).as_posix()
        msg = f"{rel_index} has no leading /** */ comment"
        raise MissingDocstringError(msg)
    comment_lines = [_COMMENT_LINE_RE.sub("", ln) for ln in match.group(1).splitlines()]
    return _collapse(" ".join(comment_lines))


def _frontend_section(root: Path) -> list[str]:
    lines = [f"## {FEATURES_ROOT}", ""]
    features_root = root / FEATURES_ROOT
    for feature_dir in sorted(p for p in features_root.iterdir() if p.is_dir()):
        index = feature_dir / "index.ts"
        if not index.exists():
            continue
        lines.append(f"- `{feature_dir.name}`: {_feature_comment(index, root)}")
    lines.append("")
    return lines


def generate_architecture_docs(root: Path = ROOT) -> str:
    lines = ["# Architecture", "", REGEN_NOTE, ""]
    for py_root in PY_ROOTS:
        lines += _py_section(root, py_root)
    lines += _frontend_section(root)
    return "\n".join(lines).rstrip("\n") + "\n"


if __name__ == "__main__":
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/architecture.md").write_text(generate_architecture_docs())
    logger.info("Generated docs/architecture.md")
