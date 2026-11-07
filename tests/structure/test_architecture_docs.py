"""Every Python module the architecture doc indexes carries a docstring.

That covers the non-init modules under the four Python roots and the
`tests/structure` rule modules. The rules index and the full package
docstrings are tested over a scaffolded tree.

Functions are imported straight from tools.generate_architecture_docs, the
same way tests/backend/test_settings_docs.py imports tools.generate_settings_docs.
No subprocess, so a red assertion points at the generator, not a script exit
code.
"""

import re
from pathlib import Path

import pytest

from tools.generate_architecture_docs import (
    FEATURES_ROOT,
    PY_ROOTS,
    STRUCTURE_ROOT,
    MissingDocstringError,
    generate_architecture_docs,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_module(path: Path, docstring: str | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f'"""{docstring}"""\n\nVALUE = 1\n' if docstring else "VALUE = 1\n"
    path.write_text(body)


_MINIMAL_PYPROJECT = """
[tool.importlinter]
root_packages = ["pkg"]

[[tool.importlinter.contracts]]
name = "layered"
type = "layers"
layers = ["pkg.a", "pkg.b"]
"""


def _scaffold(tmp_path: Path, pyproject: str = _MINIMAL_PYPROJECT) -> None:
    """A minimal tmp tree: Python roots, features and structure roots, a pyproject."""
    (tmp_path / "pyproject.toml").write_text(pyproject)
    for py_root in PY_ROOTS:
        _write_module(tmp_path / py_root / "__init__.py", f"{py_root} package.")
    (tmp_path / FEATURES_ROOT).mkdir(parents=True, exist_ok=True)
    (tmp_path / STRUCTURE_ROOT).mkdir(parents=True, exist_ok=True)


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
        if line.startswith("## "):
            current_dir = None
            continue
        if line.startswith("### "):
            current_dir = line.removeprefix("### ").strip()
            continue
        match = re.match(r"^- `([^`]+\.py)`:", line)
        if match and current_dir is not None:
            seen.append(f"{current_dir}/{match.group(1)}")

    assert sorted(seen) == sorted(expected)


_FORBIDDEN_PYPROJECT = """
[tool.importlinter]
root_packages = ["pkg"]

[[tool.importlinter.contracts]]
name = "toolkit-confined"
type = "forbidden"
source_modules = ["pkg.app"]
forbidden_modules = ["pkg.lib.secret", "pkg.lib.hidden"]
ignore_imports = [
    "pkg.app.a -> pkg.lib.secret",
]
"""


def test_contract_ignores_render_verbatim(tmp_path: Path) -> None:
    _scaffold(tmp_path, _FORBIDDEN_PYPROJECT)
    doc = generate_architecture_docs(root=tmp_path)
    assert "## Import contracts" in doc
    assert "toolkit-confined" in doc
    assert "pkg.app.a -> pkg.lib.secret" in doc


def test_added_ignore_changes_output(tmp_path: Path) -> None:
    _scaffold(tmp_path, _FORBIDDEN_PYPROJECT)
    before = generate_architecture_docs(root=tmp_path)
    extended = _FORBIDDEN_PYPROJECT.replace(
        '    "pkg.app.a -> pkg.lib.secret",\n',
        '    "pkg.app.a -> pkg.lib.secret",\n    "pkg.app.b -> pkg.lib.hidden",\n',
    )
    _scaffold(tmp_path, extended)
    after = generate_architecture_docs(root=tmp_path)
    assert before != after
    assert "pkg.app.b -> pkg.lib.hidden" in after


def test_forbidden_contract_under_one_parent_renders_open_surface(
    tmp_path: Path,
) -> None:
    _scaffold(tmp_path, _FORBIDDEN_PYPROJECT)
    for name in ("secret", "hidden", "open_one"):
        _write_module(tmp_path / "src" / "pkg" / "lib" / f"{name}.py", f"{name}.")
    _write_module(tmp_path / "src" / "pkg" / "lib" / "__init__.py", "lib.")
    _write_module(tmp_path / "src" / "pkg" / "lib" / "sub" / "__init__.py", "sub.")
    doc = generate_architecture_docs(root=tmp_path)
    assert "pkg.lib.open_one" in doc
    assert "pkg.lib.sub" in doc
    (surface,) = [ln for ln in doc.splitlines() if ln.startswith("- Open surface:")]
    assert "pkg.lib.secret" not in surface
    assert "pkg.lib.hidden" not in surface


def test_nested_forbidden_module_keeps_its_parent_child_open(tmp_path: Path) -> None:
    pyproject = _FORBIDDEN_PYPROJECT.replace(
        '["pkg.lib.secret", "pkg.lib.hidden"]',
        '["pkg.lib.secret", "pkg.lib.sub.vm"]',
    )
    _scaffold(tmp_path, pyproject)
    _write_module(tmp_path / "src" / "pkg" / "lib" / "__init__.py", "lib.")
    _write_module(tmp_path / "src" / "pkg" / "lib" / "secret.py", "secret.")
    _write_module(tmp_path / "src" / "pkg" / "lib" / "open_one.py", "open one.")
    _write_module(tmp_path / "src" / "pkg" / "lib" / "sub" / "__init__.py", "sub.")
    _write_module(tmp_path / "src" / "pkg" / "lib" / "sub" / "vm.py", "vm.")
    doc = generate_architecture_docs(root=tmp_path)
    (surface,) = [ln for ln in doc.splitlines() if ln.startswith("- Open surface:")]
    assert "`pkg.lib.sub`" in surface
    assert "`pkg.lib.open_one`" in surface
    assert "pkg.lib.secret" not in surface


def test_real_runner_toolkit_open_surface_lists_public_modules() -> None:
    doc = generate_architecture_docs(root=REPO_ROOT)
    section = doc.split("### runner-toolkit", 1)[1].split("\n### ", 1)[0]
    (surface,) = [ln for ln in section.splitlines() if ln.startswith("- Open surface:")]
    assert "`runner.control`" in surface


def test_unknown_contract_type_fails_fast(tmp_path: Path) -> None:
    _scaffold(
        tmp_path,
        _FORBIDDEN_PYPROJECT.replace('type = "forbidden"', 'type = "frobnicate"'),
    )
    with pytest.raises(ValueError, match="frobnicate"):
        generate_architecture_docs(root=tmp_path)


def test_independence_contract_renders_modules(tmp_path: Path) -> None:
    _scaffold(
        tmp_path,
        _MINIMAL_PYPROJECT
        + """
[[tool.importlinter.contracts]]
name = "siblings"
type = "independence"
modules = ["pkg.a", "pkg.b"]
""",
    )
    doc = generate_architecture_docs(root=tmp_path)
    (line,) = [ln for ln in doc.splitlines() if ln.startswith("- Modules:")]
    assert "pkg.a" in line
    assert "pkg.b" in line


def test_wildcard_forbidden_contract_renders_no_open_surface(tmp_path: Path) -> None:
    _scaffold(
        tmp_path,
        _MINIMAL_PYPROJECT
        + """
[[tool.importlinter.contracts]]
name = "door"
type = "forbidden"
source_modules = ["pkg"]
forbidden_modules = ["pkg.inner.*"]
""",
    )
    (tmp_path / "src" / "pkg" / "inner").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "inner" / "__init__.py").write_text("")
    doc = generate_architecture_docs(root=tmp_path)
    assert "Open surface" not in doc


def test_missing_contracts_section_fails_fast(tmp_path: Path) -> None:
    _scaffold(tmp_path, "[project]\nname = 'x'\n")
    with pytest.raises(ValueError, match="importlinter"):
        generate_architecture_docs(root=tmp_path)


def _rules_lines(doc: str) -> list[str]:
    section = doc.split("## Rules\n", 1)[1].split("\n## ", 1)[0]
    return [ln for ln in section.splitlines() if ln.startswith("- ")]


def test_structure_module_without_docstring_raises(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(tmp_path / STRUCTURE_ROOT / "test_x.py", None)

    with pytest.raises(MissingDocstringError) as exc_info:
        generate_architecture_docs(root=tmp_path)

    assert "tests/structure/test_x.py" in str(exc_info.value)


def test_structure_module_appears_once_with_first_paragraph(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    _write_module(
        tmp_path / STRUCTURE_ROOT / "test_x.py", "The x rule.\n\nWhy it holds."
    )
    _write_module(tmp_path / STRUCTURE_ROOT / "walker.py", None)
    _write_module(tmp_path / STRUCTURE_ROOT / "__init__.py", None)

    doc = generate_architecture_docs(root=tmp_path)

    assert _rules_lines(doc) == ["- `tests/structure/test_x.py`: The x rule."]
    assert "Why it holds." not in doc
    assert "walker.py" not in doc


def test_package_docstring_renders_every_paragraph(tmp_path: Path) -> None:
    _scaffold(tmp_path)
    pkg = tmp_path / "src" / "pypsa_app" / "widgets"
    _write_module(pkg / "__init__.py", "Widgets package.\n\nSecond\nparagraph.")
    _write_module(pkg / "gears.py", "Gears module.\n\nModule detail.")

    doc = generate_architecture_docs(root=tmp_path)

    section = doc.split("### src/pypsa_app/widgets\n", 1)[1].split("\n### ", 1)[0]
    assert "Widgets package.\n\nSecond paragraph.\n" in section
    assert "- `gears.py`: Gears module." in section
    assert "Module detail." not in doc


def test_real_rules_section_lists_every_structure_test() -> None:
    doc = generate_architecture_docs(root=REPO_ROOT)
    expected = sorted(
        f"{STRUCTURE_ROOT}/{p.name}"
        for p in (REPO_ROOT / STRUCTURE_ROOT).glob("test_*.py")
    )
    seen = sorted(
        m.group(1) for ln in _rules_lines(doc) if (m := re.match(r"^- `([^`]+)`:", ln))
    )
    assert seen == expected
