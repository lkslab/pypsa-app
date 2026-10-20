"""The emissions source: bars off the CO2 bus, or from the carriers' factors."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts import aggregate
from pypsa_app.backend.services.charts.definition import FORMS, parse_definition
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources.emissions import (
    OTHER_REMOVALS,
    OTHER_SOURCES,
    _amount,
    _arrange,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsFrame, StatisticsQuery
from recordstats.vocabulary import StatisticsFilters
from tests.charts.helpers import render_spec
from tests.helpers.networks import example_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec("emissions", params, f.records, f.networks).model_dump()


def bars_of(spec: dict[str, Any]) -> dict[str, float]:
    (series,) = spec["option"]["series"]
    return {d["name"]: d["value"] for d in series["data"]}


def test_registered_last_with_one_form() -> None:
    names = list(SOURCES)
    assert names.index("conversion_graph") < names.index("emissions")
    assert FORMS["emissions"]["emissions"].max_networks == 1
    assert parse_definition("emissions", None, {}, ["a"]).form == "emissions"


def test_generator_factors_give_primary_energy_times_the_factor(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    n = f.members[0].network
    gens = n.c.generators.static
    weights = n.snapshot_weightings["generators"]
    energy = n.c.generators.dynamic.p.mul(weights, axis=0).sum()
    factor = gens["carrier"].map(n.c.carriers.static["co2_emissions"]).fillna(0.0)
    expected = float((energy / gens["efficiency"] * factor).sum())
    assert expected > 0

    spec = render(stats_fixtures, "ac_dc_meshed")
    assert bars_of(spec) == {"gas": pytest.approx(expected)}
    assert spec["unit"] == "t_co2"
    assert spec["data"]["columns"] == ["carrier", "value"]
    assert spec["data"]["rows"] == [["gas", pytest.approx(expected)]]
    assert any("emission factors" in note for note in spec["notes"])
    assert "the network caps CO2 at 1 kt_co2" in spec["notes"]
    (series,) = spec["option"]["series"]
    assert series["colorBy"] == "data"
    assert series["data"][0]["colorKey"] == {"dimension": "carrier", "value": "gas"}
    assert spec["encoding"]["x"] == "carrier"
    assert "gas" in spec["carriers"]


def test_atmosphere_bus_bars_add_up_to_what_the_store_nets(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("carbon_management")
    query = StatisticsQuery(
        metric="energy_balance",
        networks=f.networks,
        groupby=["carrier"],
        groupby_time="sum",
        filters=StatisticsFilters(bus_carrier="co2"),
    )
    booked = compute_statistics(query, f.records).frame
    # the atmosphere store nets what the sources and removals book: here it
    # falls over the horizon, a carbon-negative scenario
    sinks = booked[booked["component"].isin(["Store", "StorageUnit"])]["value"].sum()
    assert sinks != 0

    spec = render(stats_fixtures, "carbon_management", threshold=0)
    drawn = bars_of(spec)
    assert sum(drawn.values()) == pytest.approx(-sinks, rel=1e-6)
    assert any(v > 0 for v in drawn.values())
    assert any(v < 0 for v in drawn.values())
    assert spec["unit"] == "t_co2"
    values = list(drawn.values())
    positives = [v for v in values if v > 0]
    negatives = [v for v in values if v < 0]
    assert values == [*positives, *negatives]
    assert positives == sorted(positives, reverse=True)
    assert negatives == sorted(negatives)
    assert all(name != "co2" for name in drawn)
    assert any("not booked on the co2 bus" in note for note in spec["notes"])
    assert any(note.startswith("net ") for note in spec["notes"])


def test_small_sources_pool_as_other_and_a_lone_small_removal_is_left_out(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "component": ["Link"] * 8,
            "carrier": ["coal", "gas", "oil", "a", "b", "c", "d", "dac"],
            "value": [50.0, 30.0, 20.0, 2.0, 2.0, 2.0, 2.0, -1.0],
        }
    )

    def fake(_q: object, _r: object) -> StatisticsFrame:
        return StatisticsFrame(frame, "t_co2", ("component", "carrier"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "carbon_management", threshold=0.05)
    assert bars_of(spec) == {
        "coal": 50.0,
        "gas": 30.0,
        "oil": 20.0,
        OTHER_SOURCES: 8.0,
    }
    notes = spec["notes"]
    assert any(
        "4 sources under 5.0% of the gross pooled as other sources" in n for n in notes
    )
    assert any("1 removals under 5.0% of the gross left out" in n for n in notes)
    assert any(
        n.startswith("net 107 t_co2: 108 t_co2 emitted, 1 t_co2 removed") for n in notes
    )


def test_arrange_orders_sources_then_removals_and_drops_noise() -> None:
    values = {"a": 5.0, "b": 9.0, "x": -3.0, "y": -7.0, "noise": 1e-15}
    arranged, notes = _arrange(values, 0.0, "t_co2")
    assert arranged == [("b", 9.0), ("a", 5.0), ("y", -7.0), ("x", -3.0)]
    assert notes == ["net 4 t_co2: 14 t_co2 emitted, 10 t_co2 removed"]
    assert _arrange({}, 0.1, "t_co2") == ([], [])


def test_removals_pool_too() -> None:
    values = {"a": 100.0, "x": -0.5, "y": -0.4}
    # the floor is 0.6 of the gross: both removals fall under it, their pool does not
    arranged, _notes = _arrange(values, 0.006, "t_co2")
    assert arranged == [("a", 100.0), (OTHER_REMOVALS, -0.9)]


def test_amounts_carry_an_si_prefix_on_tonnes() -> None:
    assert _amount(4.06e8, "t_co2") == "406 Mt_co2"
    assert _amount(12.5, "t_co2") == "12.5 t_co2"
    assert _amount(1.5e6, "MWh") == "1.5e+06 MWh"


def test_networks_without_emissions_are_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="books no emissions"):
        render(stats_fixtures, "model_energy")


def test_unsolved_network_is_refused(tmp_path: Path) -> None:
    record = tmp_path / "unsolved"
    write_network_record(example_network("ac_dc_meshed"), record)
    with pytest.raises(ChartRenderError, match="not solved") as caught:
        render_spec("emissions", {}, [record], ["unsolved"])
    assert "optimised dispatch" in caught.value.detail


def test_period_on_a_single_period_record_is_refused(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError, match="one period"):
        render(stats_fixtures, "ac_dc_meshed", period=2030)


def test_multi_network_call_is_refused(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    with pytest.raises(ChartRenderError, match="at most 1 network"):
        render_spec("emissions", {}, f.records, f.networks)


@pytest.fixture(scope="module")
def emitting_periods(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Three periods of one gas plant meeting one load: 30 MWh of electricity
    at 50% efficiency and 0.2 t/MWh of fuel is 12 t per period."""
    periods = [2030, 2035, 2040]
    n = pypsa.Network()
    stamps = [
        (period, ts)
        for period in periods
        for ts in pd.date_range(f"{period}-01-01", periods=2, freq="h")
    ]
    n.set_snapshots(pd.MultiIndex.from_tuples(stamps, names=["period", "timestep"]))
    n.investment_periods = periods
    n.add("Carrier", ["AC", "gas", "demand"])
    n.c.carriers.static.loc["gas", "co2_emissions"] = 0.2
    n.add("Bus", "b0", carrier="AC")
    n.add(
        "Generator",
        "plant",
        bus="b0",
        carrier="gas",
        p_nom=100.0,
        efficiency=0.5,
        marginal_cost=10.0,
    )
    n.add("Load", "load", bus="b0", carrier="demand", p_set=[10.0, 20.0] * 3)
    _status, condition = n.optimize(multi_investment_periods=True, solver_name="highs")
    assert condition == "optimal", condition
    record = tmp_path_factory.mktemp("periods") / "emitting"
    write_network_record(n, record)
    return record


def test_multi_period_record_draws_one_panel_per_period(emitting_periods: Path) -> None:
    spec = render_spec("emissions", {}, [emitting_periods], ["p"]).model_dump()
    option = spec["option"]
    titles = [t["text"] for t in option["title"]]
    assert titles == ["2030", "2035", "2040"]
    assert all(
        t["labelKey"] == {"dimension": "period", "value": t["text"]}
        for t in option["title"]
    )
    assert len(option["grid"]) == 3
    assert [s["type"] for s in option["series"]] == ["bar"] * 3
    assert spec["data"]["columns"] == ["period", "carrier", "value"]
    assert spec["data"]["rows"] == [
        [period, "gas", pytest.approx(12.0)] for period in ("2030", "2035", "2040")
    ]
    assert spec["unit"] == "t_co2"


def test_one_period_of_a_multi_period_record_draws_alone(
    emitting_periods: Path,
) -> None:
    spec = render_spec(
        "emissions", {"period": 2035}, [emitting_periods], ["p"]
    ).model_dump()
    assert "title" not in spec["option"]
    assert spec["data"]["columns"] == ["carrier", "value"]
    whole = render_spec("emissions", {}, [emitting_periods], ["p"]).model_dump()
    middle = [row for row in whole["data"]["rows"] if row[0] == "2035"]
    assert spec["data"]["rows"] == [row[1:] for row in middle]
    assert any(
        "period 2035 drawn alone of 2030, 2035, 2040" in n for n in spec["notes"]
    )
    with pytest.raises(ChartRenderError, match="no period 2031"):
        render_spec("emissions", {"period": 2031}, [emitting_periods], ["p"])
