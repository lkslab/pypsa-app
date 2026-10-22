"""The dispatch source: one carrier's operation on a zoomable time axis."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts.compilers.dispatch import CAPACITY
from pypsa_app.backend.services.charts.definition import FORMS, parse_definition
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.vocabulary import StatisticsFilters
from tests.charts.helpers import render_spec
from tests.helpers.networks import example_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore


def render(
    store: FixtureStore, fixture: str, form: str, **query: Any
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec("dispatch", query, f.records, f.networks, form).model_dump()


def by_name(spec: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for series in spec["option"]["series"]:
        out.setdefault(series["name"], []).append(series)
    return out


def test_registered_before_emissions_with_two_forms() -> None:
    names = list(SOURCES)
    assert (
        names.index("conversion_sankey")
        < names.index("dispatch")
        < names.index("emissions")
    )
    assert set(FORMS["dispatch"]) == {"storage", "generator"}
    assert all(
        rule.max_networks == 1 and rule.needs_time
        for rule in FORMS["dispatch"].values()
    )
    definition = parse_definition("dispatch", "storage", {}, ["a"])
    assert default_title(definition) == "Storage dispatch and state of charge"
    named = parse_definition("dispatch", "generator", {"carrier": "wind"}, ["a"])
    assert default_title(named) == "Generator dispatch of wind"


def test_storage_draws_two_panels_under_one_slider(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "model_energy", "storage")
    option = spec["option"]
    assert len(option["grid"]) == len(option["xAxis"]) == len(option["yAxis"]) == 2
    assert option["yAxis"][0]["name"] == "MW"
    assert option["yAxis"][1]["name"] == "MWh"
    slider, inside = option["dataZoom"]
    assert slider["type"] == "slider"
    assert slider["xAxisIndex"] == inside["xAxisIndex"] == [0, 1]
    assert option["axisPointer"] == {"link": [{"xAxisIndex": "all"}]}
    # the picked carrier is noted, and names every measurement
    [note] = [n for n in spec["notes"] if n.startswith("carrier: ")]
    carrier = note.removeprefix("carrier: ").split(",")[0]
    assert "the one of 2 that cycles the most" in note
    groups = by_name(spec)
    assert set(groups) == {
        f"{carrier} discharge",
        f"{carrier} charge",
        f"{carrier} state of charge",
    }
    for name, series in groups.items():
        # a solid average and a max/min envelope, same name, same colour, no stacking
        assert [s["sampling"] for s in series] == ["average", "max", "min"]
        assert {str(s["colorKey"]) for s in series} == {str(series[0]["colorKey"])}
        assert all("stack" not in s for s in series)
        assert series[1]["tooltip"] == {"show": False}
        assert series[1]["silent"] is True
        axis = 1 if name.endswith("state of charge") else 0
        assert (
            {s["xAxisIndex"] for s in series}
            == {s["yAxisIndex"] for s in series}
            == {axis}
        )
    charge = groups[f"{carrier} charge"][0]["data"]
    assert all(value <= 0 for _, value in charge)
    assert spec["unit"] == "MW"
    assert spec["data"]["columns"] == ["snapshot", "series", "value"]
    assert option["legend"]["data"] == list(groups)


def test_capacity_lines_match_the_capacity_statistic(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("model_energy")
    spec = render(stats_fixtures, "model_energy", "storage", carrier="battery storage")
    assert not any(n.startswith("carrier: ") for n in spec["notes"])
    groups = by_name(spec)
    power = groups["battery storage discharge"][0]["markLine"]["data"]
    energy = groups["battery storage state of charge"][0]["markLine"]["data"]
    assert [m["name"] for m in power] == [CAPACITY, CAPACITY]
    assert power[1]["yAxis"] == -power[0]["yAxis"]
    assert [m["name"] for m in energy] == [CAPACITY]
    statistic = compute_statistics(
        StatisticsQuery(
            metric="optimal_capacity",
            networks=f.networks,
            groupby=["carrier"],
            filters=StatisticsFilters(
                carrier="battery storage", components=["StorageUnit"]
            ),
        ),
        f.records,
    ).frame
    assert power[0]["yAxis"] == pytest.approx(float(statistic["value"].sum()))
    assert "markLine" not in groups["battery storage charge"][0]


def test_an_unknown_carrier_is_refused_naming_the_candidates(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError, match="battery storage"):
        render(stats_fixtures, "model_energy", "storage", carrier="flywheel")
    with pytest.raises(ChartRenderError, match="not a generator carrier; try"):
        render(stats_fixtures, "ac_dc_meshed", "generator", carrier="battery storage")


def test_a_generator_draws_one_panel_against_its_capacity(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "ac_dc_meshed", "generator", carrier="wind")
    option = spec["option"]
    assert len(option["grid"]) == 1
    assert "legend" not in option
    [solid, high, low] = option["series"]
    assert solid["name"] == high["name"] == low["name"] == "wind"
    [mark] = solid["markLine"]["data"]
    assert mark["name"] == CAPACITY
    assert mark["yAxis"] > max(value for _, value in solid["data"])
    assert option["dataZoom"][0]["xAxisIndex"] == [0]


def test_a_window_cuts_every_series(stats_fixtures: FixtureStore) -> None:
    window = {"start": "2019-01-01T00:00:00", "end": "2019-01-08T00:00:00"}
    spec = render(stats_fixtures, "model_energy", "storage", window=window)
    for series in spec["option"]["series"]:
        stamps = [stamp for stamp, _ in series["data"]]
        assert len(stamps) == 7 * 8
        assert max(stamps) < "2019-01-08"


def test_an_unsolved_record_is_refused(tmp_path: Path) -> None:
    record = tmp_path / "unsolved"
    write_network_record(example_network("storage_hvdc"), record)
    with pytest.raises(ChartRenderError, match="not solved"):
        render_spec("dispatch", {}, [record], ["n"], "storage")
