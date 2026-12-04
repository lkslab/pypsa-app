"""Generate docs/dev/architecture.md from module docstrings and feature-barrel comments.

Walks the `PY_ROOTS` (`src/pypsa_app`, `src/knowledge`, `src/runner`,
`src/recordstats`), skipping
`src/pypsa_app/backend/alembic` and any `__pycache__`, and renders one
section per package directory: the package's `__init__` docstring in full,
every paragraph, then each module's first docstring paragraph. It then
walks `frontend/app/src/features` and renders one bullet per feature
barrel's leading `/** ... */` comment. Every
non-`__init__` Python module under those roots, and every feature
barrel, must carry the text this reads from, or generation raises
`MissingDocstringError` naming the offending path, so this doubles as a
docstring/barrel-comment freshness check.

Also renders every contract declared under `[tool.importlinter]` in
`pyproject.toml` (name, type, shape, every `ignore_imports` entry verbatim) as
an `## Import contracts` section, so a contract edit shows up as a doc diff.

After the contracts, a `## Rules` section lists every `tests/structure`
module except the `STRUCTURE_HELPERS` with the first paragraph of its
docstring, so the structural rules are indexed from the tests that enforce
them. A structure module without a docstring raises `MissingDocstringError`
too.
"""

import ast
import logging
import os
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

PY_ROOTS = [
    "src/pypsa_app",
    "src/knowledge",
    "src/runner",
    "src/recordstats",
]
SKIP_DIR_PREFIXES = ("src/pypsa_app/backend/alembic",)
FEATURES_ROOT = "frontend/app/src/features"
STRUCTURE_ROOT = "tests/structure"
STRUCTURE_HELPERS = ("__init__.py", "walker.py")

REGEN_NOTE = (
    "Generated from module docstrings and feature-barrel comments; "
    "regenerate with `uv run --no-sync python tools/generate_architecture_docs.py`. "
    "Terms such as store, site tier, snapshot and proposal are defined in "
    "[the glossary](../glossary.md)."
)

CHARTS_NOTE = "The chart pipeline end to end: [charts.md](charts.md)."

_BLOCK_COMMENT_RE = re.compile(r"\A/\*\*(.*?)\*/", re.DOTALL)
_COMMENT_LINE_RE = re.compile(r"^\s*\*\s?")


class MissingDocstringError(Exception):
    """A module or feature barrel required to document itself lacks the text."""


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _first_paragraph(docstring: str) -> str:
    return _collapse(docstring.strip().split("\n\n", 1)[0])


def _docstring(path: Path) -> str | None:
    return ast.get_docstring(ast.parse(path.read_text()))


def _module_doc(path: Path) -> str | None:
    """First docstring paragraph of a Python module, or None when it has none."""
    doc = _docstring(path)
    return _first_paragraph(doc) if doc else None


def _required_module_doc(path: Path, root: Path) -> str:
    doc = _module_doc(path)
    if doc is None:
        msg = f"{path.relative_to(root).as_posix()} has no module docstring"
        raise MissingDocstringError(msg)
    return doc


def _package_paragraphs(init: Path) -> list[str]:
    """Every paragraph of a package docstring, each collapsed to one line."""
    doc = _docstring(init)
    if not doc:
        return []
    return [_collapse(par) for par in doc.strip().split("\n\n") if par.strip()]


def _is_skipped(rel_dir: str) -> bool:
    return any(
        rel_dir == prefix or rel_dir.startswith(prefix + "/")
        for prefix in SKIP_DIR_PREFIXES
    )


def _module_dirs(root: Path, py_root: str) -> list[Path]:
    """Directories under py_root holding an `__init__.py` or a module, sorted."""
    result = []
    for dirpath, dirnames, filenames in os.walk(root / py_root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if _is_skipped(rel_dir):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        if any(f.endswith(".py") for f in filenames):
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
            for paragraph in _package_paragraphs(init):
                lines.append(paragraph)
                lines.append("")
        modules = sorted(
            p
            for p in directory.iterdir()
            if p.suffix == ".py" and p.name != "__init__.py"
        )
        if modules:
            lines += [f"- `{m.name}`: {_required_module_doc(m, root)}" for m in modules]
            lines.append("")
    return lines


def _rules_section(root: Path) -> list[str]:
    lines = [
        "## Rules",
        "",
        f"Each line is the first paragraph of a `{STRUCTURE_ROOT}` module's docstring.",
        "",
    ]
    modules = sorted(
        p
        for p in (root / STRUCTURE_ROOT).glob("*.py")
        if p.name not in STRUCTURE_HELPERS
    )
    for module in modules:
        rel = module.relative_to(root).as_posix()
        lines.append(f"- `{rel}`: {_required_module_doc(module, root)}")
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


def _code_list(items: list[str]) -> str:
    return ", ".join(f"`{item}`" for item in items)


def _open_surface(root: Path, forbidden: list[str]) -> list[str] | None:
    """Direct children of the forbidden modules' shared parent, minus those modules.

    The parent is the shallowest forbidden module's parent package. None
    if any forbidden module is a wildcard (it forbids the very children this
    would list as open), or unless every other forbidden module sits at or
    below that package and it is internal and found under `src/`. A forbidden
    module deeper in that package
    (`runner.exechost.app`) is a private submodule of an otherwise open child:
    the child stays in the surface, only the shared-parent children that are
    themselves forbidden drop out.
    """
    if any("*" in mod for mod in forbidden):
        return None
    parents = {mod.rpartition(".")[0] for mod in forbidden}
    if "" in parents:
        return None
    parent = min(parents, key=lambda p: p.count("."))
    if any(p != parent and not p.startswith(f"{parent}.") for p in parents):
        return None
    parent_dir = root / "src" / parent.replace(".", "/")
    if not parent_dir.is_dir():
        return None
    children = set()
    for entry in parent_dir.iterdir():
        if entry.name == "__pycache__" or entry.name.startswith("__init__"):
            continue
        if entry.suffix == ".py":
            children.add(f"{parent}.{entry.stem}")
        elif entry.is_dir() and (entry / "__init__.py").exists():
            children.add(f"{parent}.{entry.name}")
    return sorted(children - set(forbidden))


def _contract_shape(root: Path, contract: dict) -> list[str]:
    kind = contract["type"]
    lines: list[str] = []
    if kind == "layers":
        if containers := contract.get("containers"):
            lines.append(f"- Containers: {_code_list(containers)}")
        lines.append("- Layers, highest first:")
        lines += [f"  {i}. `{layer}`" for i, layer in enumerate(contract["layers"], 1)]
    elif kind == "forbidden":
        forbidden = contract["forbidden_modules"]
        lines.append(f"- Source: {_code_list(contract['source_modules'])}")
        lines.append(f"- Forbidden: {_code_list(forbidden)}")
        surface = _open_surface(root, forbidden)
        if surface is not None:
            lines.append(f"- Open surface: {_code_list(surface)}")
    elif kind == "independence":
        lines.append(f"- Modules: {_code_list(contract['modules'])}")
    else:
        msg = f"unknown import-linter contract type {kind!r} in {contract['name']!r}"
        raise ValueError(msg)
    return lines


def _contracts_section(root: Path) -> list[str]:
    config = tomllib.loads((root / "pyproject.toml").read_text())
    contracts = config.get("tool", {}).get("importlinter", {}).get("contracts")
    if not contracts:
        msg = "pyproject.toml has no [tool.importlinter] contracts to render"
        raise ValueError(msg)
    lines = ["## Import contracts", ""]
    for contract in contracts:
        lines += [f"### {contract['name']}", "", f"- Type: `{contract['type']}`"]
        lines += _contract_shape(root, contract)
        ignores = contract.get("ignore_imports", [])
        if ignores:
            lines.append("- Ignored imports:")
            lines += [f"  - `{entry}`" for entry in ignores]
        lines.append("")
    return lines


def generate_architecture_docs(root: Path = ROOT) -> str:
    lines = ["# Architecture", "", REGEN_NOTE, "", CHARTS_NOTE, ""]
    lines += _contracts_section(root)
    lines += _rules_section(root)
    for py_root in PY_ROOTS:
        lines += _py_section(root, py_root)
    lines += _frontend_section(root)
    return "\n".join(lines).rstrip("\n") + "\n"


if __name__ == "__main__":
    (ROOT / "docs/dev").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs/dev/architecture.md").write_text(generate_architecture_docs())
    logger.info("Generated docs/dev/architecture.md")
