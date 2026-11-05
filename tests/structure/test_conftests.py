"""The root conftest stays import-light, so suites without the app never load it.

Tests under `tests/runner`, `tests/recordstats` and `tests/integration` collect
through `tests/conftest.py`, and the app world lives in `tests/support/worlds.py`.
"""

import ast
import subprocess
import sys
from pathlib import Path

from tests.structure.walker import REPO_ROOT, parse

ROOT_CONFTEST = REPO_ROOT / "tests" / "conftest.py"
APP_PACKAGES = ("pypsa_app", "pypsa", "runner", "knowledge")


def _module_level_imports(path: Path) -> set[str]:
    """Top-level packages imported at module level, `TYPE_CHECKING` included."""
    tree = parse(path)
    names: set[str] = set()
    for node in tree.body:
        for child in ast.walk(node) if isinstance(node, ast.If) else [node]:
            if isinstance(child, ast.Import):
                names.update(alias.name.split(".")[0] for alias in child.names)
            elif isinstance(child, ast.ImportFrom) and child.module and not child.level:
                names.add(child.module.split(".")[0])
    return names


def test_root_conftest_imports_no_app() -> None:
    imported = _module_level_imports(ROOT_CONFTEST)
    assert not imported & set(APP_PACKAGES), sorted(imported & set(APP_PACKAGES))


def test_root_conftest_import_is_stdlib_only() -> None:
    code = (
        "import sys, tests.conftest; "
        "print(sorted(m for m in sys.modules "
        f"if m.split('.')[0] in {APP_PACKAGES!r}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "[]"
