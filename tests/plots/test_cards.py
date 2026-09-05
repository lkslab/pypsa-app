"""Render every CardCase against the fixture network and pin its numbers.

PLOT_BLESS=1 rewrites tests/fixtures/plots/expected/<card><suffix>.json
from the current render instead of asserting against it. Run once after
an intentional data-path change, then commit the diff.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from tests.plots import conftest
from tests.plots.cards import CARDS

if TYPE_CHECKING:
    from pathlib import Path

    from tests.plots.cards import CardCase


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
    """params.layer == "fleet" must land in meta.json verbatim. This is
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


def test_merit_order_without_duals_falls_back_to_nameplate(tmp_path: Path) -> None:
    """No buses_t.marginal_price (an unsolved network, or duals dropped)
    means merit_order can cross-check nothing: fuel-fed links cost only
    their own marginal_cost (no fuel-bus dual added), the true "nameplate"
    order, and the caption drops its "solved mean nodal price" clause
    instead of reporting a stale or fabricated number."""
    import pypsa

    n = pypsa.Network(str(conftest.NETWORK))
    n.buses_t.marginal_price = n.buses_t.marginal_price.drop(
        columns=n.buses_t.marginal_price.columns
    )
    assert n.buses_t.marginal_price.empty
    no_duals_nc = tmp_path / "no_duals.nc"
    n.export_to_netcdf(str(no_duals_nc))

    outdir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pypsa_app.plots.cards.merit_order",
            "--network",
            str(no_duals_nc),
            "--source",
            json.dumps({"kind": "network", "path": "no_duals.nc"}),
            "--reference",
            "none",
            "--outdir",
            str(outdir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr

    meta = json.loads((outdir / "meta.json").read_text())
    numbers = meta["numbers"]
    assert "mean_nodal_price_eur_mwh" not in numbers
    assert "solved mean nodal price" not in meta["caption"]

    # with duals (the plain merit_order pin), the H2 Fuel Cell link is
    # costed at (marginal_cost + fuel-bus dual)/efficiency and lands as the
    # most expensive unit. Without duals the fuel term drops to zero and it
    # falls back to its bare marginal_cost, the nameplate order
    with_duals = json.loads((conftest.EXPECTED / "merit_order.json").read_text())
    fuel_cell_with_duals = with_duals["marginal_cost_eur_mwh_by_carrier"][
        "H2 Fuel Cell"
    ]
    fuel_cell_nameplate = numbers["marginal_cost_eur_mwh_by_carrier"]["H2 Fuel Cell"]
    assert fuel_cell_nameplate < fuel_cell_with_duals
    assert fuel_cell_nameplate == pytest.approx(0.0)


def test_flow_map_h2_without_pipelines_errors(tmp_path: Path) -> None:
    """The QA fixture carries AC/DC transmission only, no H2 pipeline
    links, so asking flow_map for carrier=H2 is a wrong ask: it errors
    honestly (exit 1) naming the transport systems that ARE present,
    rather than drawing an empty or fabricated map."""
    outdir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pypsa_app.plots.cards.flow_map",
            "--network",
            str(conftest.NETWORK),
            "--source",
            json.dumps({"kind": "network", "path": "eur_mini.nc"}),
            "--reference",
            "none",
            "--params",
            json.dumps({"carrier": "H2"}),
            "--basemaps",
            str(conftest.BASEMAPS),
            "--outdir",
            str(outdir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 1
    assert "no 'H2' transport in this network" in proc.stderr
    assert "elec" in proc.stderr


def test_compare_scenarios_duplicate_labels_errors(tmp_path: Path) -> None:
    """--labels must be unique (lib.parse_multi_args' own check): a
    duplicate is ambiguous as a deltas reference and as a stacked-bar key,
    so compare_scenarios exits non-zero naming the duplicate rather than
    silently picking one."""
    outdir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pypsa_app.plots.cards.compare_scenarios",
            "--networks",
            f"{conftest.NETWORK},{conftest.NETWORK}",
            "--sources",
            json.dumps(
                [
                    {"kind": "network", "path": "eur_mini.nc"},
                    {"kind": "network", "path": "eur_mini.nc"},
                ]
            ),
            "--labels",
            "dup,dup",
            "--outdir",
            str(outdir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode != 0
    assert "dup" in proc.stderr
    assert "not unique" in proc.stderr


def test_pathway_expansion_single_multi_period_network_errors(tmp_path: Path) -> None:
    """pathway_expansion dropped zygon's per-period (perfect foresight)
    branch: a single network carrying >= 2 investment_periods would
    otherwise silently render as one filename-parsed horizon, hiding the
    other periods entirely. It must error instead, naming the fix (pass
    one network per horizon)."""
    import pypsa

    n = pypsa.Network(str(conftest.NETWORK))
    n.investment_periods = [2030, 2050]
    multi_period_nc = tmp_path / "multi_period.nc"
    n.export_to_netcdf(str(multi_period_nc))

    outdir = tmp_path / "out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pypsa_app.plots.cards.pathway_expansion",
            "--networks",
            str(multi_period_nc),
            "--sources",
            json.dumps([{"kind": "network", "path": "multi_period.nc"}]),
            "--labels",
            "a",
            "--params",
            json.dumps({"horizons": [2040]}),
            "--outdir",
            str(outdir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode != 0
    assert "investment_periods" in proc.stderr
    assert "one network per horizon" in proc.stderr


def test_plot_bless_rewrites_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PLOT_BLESS=1 writes the pin file from the render, skipping the
    assertion against it. Exercised against a throwaway pin directory so
    a bless run in CI never touches the committed fixtures."""
    monkeypatch.setattr(conftest, "EXPECTED", tmp_path / "expected")
    monkeypatch.setenv("PLOT_BLESS", "1")

    case = CARDS[0]
    test_card_renders(case, tmp_path)

    pin_path = tmp_path / "expected" / f"{case.card}{case.suffix}.json"
    assert pin_path.is_file()
    assert json.loads(pin_path.read_text())
