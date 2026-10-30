"""The technology costs before any network: one family's rows compared on
technology-data, read from the dataset store (input plot i16)."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.schemas.charts import TechnologyCostsQuery
from pypsa_app.backend.services.charts import technology_table as table_module
from pypsa_app.backend.services.charts.definition import FORMS, parse_definition
from pypsa_app.backend.services.charts.inputs.catalogue import (
    input_definition,
    input_plot,
)
from pypsa_app.backend.services.charts.inputs.technology_assumptions import SOURCE
from pypsa_app.backend.services.charts.registry import INPUTS
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from tests.helpers.settings import settings_override
from tests.helpers.storedata import write_demo_store

if TYPE_CHECKING:
    from pathlib import Path

STEAM = "gas boiler steam"


@pytest.fixture(autouse=True)
def demo_store(tmp_path: Path, _restore_installed_settings: None) -> None:
    settings_override(data_dir=str(tmp_path))
    write_demo_store()


def _render(tmp_path: Path, **query: Any) -> dict[str, Any]:
    return SOURCE.render("bar", TechnologyCostsQuery(**query), tmp_path).model_dump()


def _rows(spec: dict[str, Any]) -> dict[tuple[str, str], float | None]:
    return {(r[0], r[1]): r[2] for r in spec["data"]["rows"]}


def _order(spec: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for row in spec["data"]["rows"]:
        if row[0] not in seen:
            seen.append(row[0])
    return seen


def test_registered_as_an_input_bar_that_takes_no_network() -> None:
    rule = FORMS["technology_assumptions"]["bar"]
    assert (rule.max_networks, rule.needs_networks) == (0, False)
    assert "technology_assumptions" in INPUTS
    with pytest.raises(ChartRenderError, match="not a network"):
        parse_definition("technology_assumptions", "bar", {}, ["n"])


def test_the_steam_family_draws_its_shown_rows_reference_first(
    tmp_path: Path,
) -> None:
    spec = _render(tmp_path, family="industry_steam")
    assert _order(spec) == [
        STEAM,
        "electric boiler steam",
        "industrial heat pump high temperature",
        "solid biomass boiler steam",
    ]
    rows = _rows(spec)
    assert rows[STEAM, "Investment"] == pytest.approx(57.5516)
    assert rows["industrial heat pump high temperature", "Efficiency"] == 3.05
    assert rows[STEAM, "Running cost"] == pytest.approx(28.4158 / 0.93 + 1.2661)
    notes = " ".join(spec["notes"])
    assert spec["notes"][0].startswith(f"To build, against {STEAM}:")
    assert "a capture plant the run adds" in notes
    assert "no planning horizon given: technology-data's 2030 table shown" in notes
    assert spec["carriers"] == {}


def test_n_cuts_and_technologies_add_within_the_family(tmp_path: Path) -> None:
    cut = _render(tmp_path, family="industry_steam", n=2)
    assert _order(cut) == [STEAM, "electric boiler steam"]
    added = _render(
        tmp_path,
        family="industry_steam",
        n=2,
        technologies=["solid biomass boiler steam"],
    )
    assert _order(added) == [
        STEAM,
        "electric boiler steam",
        "solid biomass boiler steam",
    ]
    with pytest.raises(ChartRenderError, match="compared in industry_firing"):
        _render(tmp_path, family="industry_steam", technologies=["direct firing gas"])


def test_every_panel_leaves_room_for_the_value_label(tmp_path: Path) -> None:
    """The client prints each bar's value outward of it; the panel's value
    axis keeps headroom so the label stays off the next panel's categories,
    and its ticks hide rather than overlap on a narrow panel."""
    spec = _render(tmp_path)
    option = spec["option"]
    room = {"xAxis": "25%", "yAxis": "12%"}  # along a bar, up a column
    value_axes = [
        (key, a)
        for key in ("xAxis", "yAxis")
        for a in option[key]
        if a["type"] == "value"
    ]
    assert len(value_axes) == len(option["grid"])
    for key, axis in value_axes:
        assert axis["boundaryGap"] == [0, room[key]]
        assert axis["axisLabel"]["hideOverlap"] is True


def test_without_a_family_the_baseline_is_firm_power(tmp_path: Path) -> None:
    spec = _render(tmp_path)
    assert _order(spec) == ["CCGT", "OCGT"]
    definition = parse_definition("technology_assumptions", "bar", {}, [])
    assert default_title(definition) == "Technology costs: Firm electricity"


def test_direct_firing_names_the_hydrogen_placeholder(tmp_path: Path) -> None:
    spec = _render(tmp_path, family="industry_firing", year=2040)
    assert _order(spec) == ["direct firing gas", "direct firing solid fuels"]
    notes = " ".join(spec["notes"])
    assert "ten times gas direct firing" in notes
    assert "costs_2040.csv" in notes
    assert "no planning horizon" not in notes


def test_a_family_the_table_cannot_fill_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ChartRenderError, match="no technology family fusion"):
        _render(tmp_path, family="fusion")
    # the fixture's cost table holds no synthetic fuel row
    with pytest.raises(
        ChartRenderError, match="fewer than two rows of synthetic_fuels"
    ):
        _render(tmp_path, family="synthetic_fuels")


def test_a_table_for_another_version_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.charts.inputs import technology_assumptions

    other = replace(table_module.technology_table(), version="v0.13.0")
    monkeypatch.setattr(technology_assumptions, "technology_table", lambda: other)
    with pytest.raises(
        ChartRenderError, match=r"reviewed for technology-data v0\.13\.0"
    ):
        _render(tmp_path, family="industry_steam")


def test_i16_is_an_input_plot_whose_family_is_left_open(tmp_path: Path) -> None:
    plot = input_plot("i16-technology-costs")
    assert plot is not None
    assert (plot.dataset, plot.decides) == ("costs", ("family",))
    definition = input_definition(plot, ["gb"], None)
    assert (definition.source, definition.form) == ("technology_assumptions", "bar")
    # the cost table frames no countries
    assert definition.query == {}
    # the render cache keys on every year's table
    assert len(SOURCE.files(TechnologyCostsQuery(), tmp_path)) == 7
