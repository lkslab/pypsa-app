"""No test sleeps to wait for something.

A sleep is a guess about how long a thing takes: too short and the test flakes,
too long and the suite crawls. Tests wait on an observable with
`tests.support.waiting` instead. `asyncio.sleep(0)` (a plain yield) and
`tests/support/**` are allowed, and so are the files in `EXEMPT`, where the
elapsed time is the behavior under test.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import TESTS_ROOT, bindings, dotted, parse, py_files, where

if TYPE_CHECKING:
    from pathlib import Path

SLEEPS = frozenset({"time.sleep", "asyncio.sleep", "anyio.sleep", "trio.sleep"})

# Path relative to `tests/` -> why the elapsed time is the behavior under test.
EXEMPT: dict[str, str] = {
    "integration/test_runs.py": (
        "`sample_interval`: the sampling loop that watches a queued run stay "
        "QUEUED for 30s is the measurement"
    ),
    "runner/calls/test_executor.py": (
        "slow consumers that stall past the 1s exec deadline, the deadline "
        "behavior is under test"
    ),
    "runner/vm/test_executor_kvm.py": (
        "a slow consumer that stalls past the 1s exec deadline is the behavior "
        "under test"
    ),
    "runner/test_wrapper.py": (
        "the quiet window of two heartbeat intervals is the assertion"
    ),
}


def _is_zero(call: ast.Call) -> bool:
    first = call.args[0] if call.args else None
    return (
        isinstance(first, ast.Constant)
        and first.value == 0
        and not isinstance(first.value, bool)
    )


def sleeps(root: Path) -> list[str]:
    """`path:line` of every sleep call outside `tests/support` and `EXEMPT`."""
    found = []
    for path in py_files(root):
        if path.relative_to(root).parts[0] == "support":
            continue
        if path.relative_to(root).as_posix() in EXEMPT:
            continue
        tree = parse(path)
        bound = bindings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _is_zero(node):
                continue
            name = dotted(node.func)
            if name is None:
                continue
            head, _, rest = name.partition(".")
            resolved = (
                f"{bound[head]}.{rest}"
                if rest and head in bound
                else bound.get(name, name)
            )
            if resolved in SLEEPS:
                found.append(f"{where(path, node)} -> {resolved}")
    return sorted(found)


def test_no_test_sleeps() -> None:
    assert sleeps(TESTS_ROOT) == []


def test_planted_sleep_is_reported(tmp_path: Path) -> None:
    (tmp_path / "test_a.py").write_text(
        '"""Planted."""\n\nimport time\nfrom asyncio import sleep\n\n'
        "time.sleep(0.1)\nsleep(0)\nsleep(1)\n"
    )
    (tmp_path / "support").mkdir()
    (tmp_path / "support" / "waiting.py").write_text("import time\ntime.sleep(1)\n")

    assert sleeps(tmp_path) == [
        f"{tmp_path / 'test_a.py'}:6 -> time.sleep",
        f"{tmp_path / 'test_a.py'}:8 -> asyncio.sleep",
    ]


def test_exempt_keys_exist() -> None:
    assert [key for key in EXEMPT if not (TESTS_ROOT / key).is_file()] == []
