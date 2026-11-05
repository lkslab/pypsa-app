"""The `recordstats` door: export lists agree and importing it stays light."""

import ast
import subprocess
import sys

import recordstats
from tests.structure.walker import SRC_ROOT, parse


def test_exports_agree_and_door_imports_light() -> None:
    code = (
        "import sys, recordstats; "
        "assert not {'pandas','pypsa','duckdb'} & set(sys.modules), 'heavy import'; "
        "assert set(recordstats.__all__) == set(recordstats._EXPORTS); "
        "[getattr(recordstats, n) for n in recordstats.__all__]"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_setting_the_cache_capacity_loads_no_engine() -> None:
    code = (
        "import sys; from recordstats import set_cache_capacity; "
        "set_cache_capacity(8); "
        "heavy = {'pandas','pypsa','duckdb'} & set(sys.modules); "
        "assert not heavy, heavy"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_type_checking_block_mirrors_the_exports() -> None:
    tree = parse(SRC_ROOT / "recordstats" / "__init__.py")
    guard = next(
        node
        for node in tree.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "TYPE_CHECKING"
    )
    declared = {
        alias.name: node.module
        for node in guard.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }

    assert set(declared) == set(recordstats._EXPORTS)
    assert declared == recordstats._EXPORTS
