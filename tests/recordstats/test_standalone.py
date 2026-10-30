"""The recordstats suite runs without the app, so the package stays extractable."""

from __future__ import annotations

from pathlib import Path

from tests.test_layering import imports_of

SUITE = Path(__file__).parent
SRC = SUITE.parents[1] / "src"
FORBIDDEN = {
    path.name
    for path in SRC.iterdir()
    if path.is_dir() and not path.name.endswith(".egg-info")
} - {"recordstats"}


def test_no_recordstats_test_imports_the_app() -> None:
    assert FORBIDDEN
    offenders = {
        path.name: sorted(m for m in imports_of(path) if m.split(".")[0] in FORBIDDEN)
        for path in sorted(SUITE.glob("*.py"))
    }
    assert {name: mods for name, mods in offenders.items() if mods} == {}
