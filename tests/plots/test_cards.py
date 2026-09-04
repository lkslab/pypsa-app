"""Render every CardCase against the fixture network and pin its numbers.

PLOT_BLESS=1 rewrites tests/fixtures/plots/expected/<card><suffix>.json
from the current render instead of asserting against it -- run once after
an intentional data-path change, then commit the diff.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from plots import conftest
from plots.cards import CARDS

if TYPE_CHECKING:
    from pathlib import Path

    from plots.cards import CardCase


@pytest.mark.parametrize("case", CARDS, ids=lambda c: f"{c.card}{c.suffix}")
def test_card_renders(case: CardCase, tmp_path: Path) -> None:
    outdir = tmp_path / "out"
    proc = conftest.render_card(case, outdir)
    assert proc.returncode == 0, proc.stderr

    for name in ("figure.png", "figure.html", "meta.json"):
        assert (outdir / name).is_file(), (
            f"missing {name}: {proc.stdout}\n{proc.stderr}"
        )

    meta = json.loads((outdir / "meta.json").read_text())
    for key in ("plot_id", "source", "numbers", "caption"):
        assert meta.get(key), f"meta.json's '{key}' is empty: {meta}"

    pin_path = conftest.EXPECTED / f"{case.card}{case.suffix}.json"
    if os.environ.get("PLOT_BLESS") == "1":
        pin_path.parent.mkdir(parents=True, exist_ok=True)
        pin_path.write_text(
            json.dumps(meta["numbers"], indent=1, sort_keys=True) + "\n"
        )
        return

    pinned = json.loads(pin_path.read_text())
    mismatch = conftest.numbers_match(pinned, meta["numbers"])
    assert mismatch is None, mismatch


def test_network_map_fleet_param_lands_in_meta(tmp_path: Path) -> None:
    """params.layer == "fleet" must land in meta.json verbatim -- this is
    exactly what referee.report._figure_matches compares a FigureSpec's
    required params against for the Validation section's `network_map
    {layer: fleet}` slot."""
    case = next(
        c for c in CARDS if c.card == "network_map" and c.params.get("layer") == "fleet"
    )
    outdir = tmp_path / "out"
    proc = conftest.render_card(case, outdir)
    assert proc.returncode == 0, proc.stderr

    meta = json.loads((outdir / "meta.json").read_text())
    assert meta["params"]["layer"] == "fleet"


def test_plot_bless_rewrites_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PLOT_BLESS=1 writes the pin file from the render, skipping the
    assertion against it -- exercised against a throwaway pin directory so
    a bless run in CI never touches the committed fixtures."""
    monkeypatch.setattr(conftest, "EXPECTED", tmp_path / "expected")
    monkeypatch.setenv("PLOT_BLESS", "1")

    case = CARDS[0]
    test_card_renders(case, tmp_path)

    pin_path = tmp_path / "expected" / f"{case.card}{case.suffix}.json"
    assert pin_path.is_file()
    assert json.loads(pin_path.read_text())
