"""INDEX.md is the routing table the plotter agent reads: every module
under cards/ must have a catalogue entry, and nothing else may masquerade
as one (a stale or renamed card would silently stop routing)."""

from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

# the catalogue tables' id column: a table row opening with a single
# backtick-quoted lowercase_underscore token, e.g. `| `compare_runs` | ...`
_ID_ROW = re.compile(r"^\| `([a-z][a-z_]*)` \|", re.MULTILINE)

_REPO = Path(__file__).resolve().parent.parent.parent
_CARDS_DIR = _REPO / "src" / "pypsa_app" / "plots" / "cards"
_INDEX = _REPO / "src" / "pypsa_app" / "plots" / "INDEX.md"


def _card_modules() -> set[str]:
    return {p.stem for p in _CARDS_DIR.glob("*.py") if p.stem != "__init__"}


def test_index_lists_every_card_and_nothing_else() -> None:
    catalogued = set(_ID_ROW.findall(_INDEX.read_text()))
    assert catalogued == _card_modules()


def test_index_ships_as_package_data() -> None:
    text = files("pypsa_app.plots").joinpath("INDEX.md").read_text()
    for module in _card_modules():
        assert module in text, f"{module} missing from the shipped INDEX.md"
