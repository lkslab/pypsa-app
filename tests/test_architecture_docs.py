"""Every non-init module under the three Python roots carries a docstring.

Functions are imported straight from scripts.generate_architecture_docs, the
same way tests/test_settings_docs.py imports scripts.generate_settings_docs.
No subprocess, so a red assertion points at the generator, not a script exit
code.
"""

import re
from pathlib import Path

import pytest

from scripts.generate_architecture_docs import (
    FEATURES_ROOT,
    PY_ROOTS,
    MissingDocstringError,
    generate_architecture_docs,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_module(path: Path, docstring: str | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f'"""{docstring}"""\n\nVALUE = 1\n' if docstring else "VALUE = 1\n"
    path.write_text(body)


def _scaffold(tmp_path: Path) -> None:
    """A minimal tmp tree with the three Python roots and the frontend features root."""
    for py_root in PY_ROOTS:
        _write_module(tmp_path / py_root / "__init__.py", f"{py_root} package.")
    (tmp_path / FEATURES_ROOT).mkdir(parents=True, exist_ok=True)


def test_regenerated_doc_matches_committed_output() -> None:
    docs_path = REPO_ROOT / "docs" / "architecture.md"
    assert docs_path.read_text() == generate_architecture_docs(root=REPO_ROOT)


def test_module_without_docstring_raises_missing_docstring_error(
    tmp_path: Path,
) -> None:
    _scaffold(tmp_path)
    offender = tmp_path / "src" / "pypsa_app" / "widgets.py"
    _write_module(offender, None)

    with pytest.raises(MissingDocstringError) as exc_info:
        generate_architecture_docs(root=tmp_path)

    assert "src/pypsa_app/widgets.py" in str(exc_info.value)


def test_feature_barrel_without_leading_comment_raises(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    barrel = tmp_path / FEATURES_ROOT / "widgets" / "index.ts"
    barrel.parent.mkdir(parents=True, exist_ok=True)
    barrel.write_text('export { default as Widgets } from "./Widgets"\n')

    with pytest.raises(MissingDocstringError) as exc_info:
        generate_architecture_docs(root=tmp_path)

    assert "frontend/app/src/features/widgets/index.ts" in str(exc_info.value)


def test_knowledge_and_alembic_dirs_absent_from_output() -> None:
    doc = generate_architecture_docs(root=REPO_ROOT)
    assert "src/pypsa_app/knowledge" not in doc
    assert "src/pypsa_app/backend/alembic" not in doc


def test_every_non_init_module_appears_exactly_once() -> None:
    doc = generate_architecture_docs(root=REPO_ROOT)
    skip_prefixes = ("src/pypsa_app/knowledge", "src/pypsa_app/backend/alembic")
    expected: list[str] = []
    for py_root in PY_ROOTS:
        for path in sorted((REPO_ROOT / py_root).rglob("*.py")):
            if "__pycache__" in path.parts or path.name == "__init__.py":
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            if any(
                rel == prefix or rel.startswith(prefix + "/")
                for prefix in skip_prefixes
            ):
                continue
            expected.append(rel)

    assert expected, "expected at least one module to check against the doc"

    # Filenames repeat across directories (many `deps.py`, `cache.py`, ...),
    # so pair each bullet with the `### <dir>` heading it falls under to
    # rebuild the full repo-relative path the doc claims to document.
    seen: list[str] = []
    current_dir: str | None = None
    for line in doc.splitlines():
        if line.startswith("### "):
            current_dir = line.removeprefix("### ").strip()
            continue
        match = re.match(r"^- `([^`]+\.py)`:", line)
        if match and current_dir is not None:
            seen.append(f"{current_dir}/{match.group(1)}")

    assert sorted(seen) == sorted(expected)
