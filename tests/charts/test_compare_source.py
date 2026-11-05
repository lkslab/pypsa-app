"""The compare source: one statistic across several scenarios, side by side."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.schemas.charts import CompareQuery
from pypsa_app.backend.services.charts.compilers import compare as compare_compiler
from pypsa_app.backend.services.charts.definition import (
    COMPARE_MAX,
    FORMS,
    parse_definition,
)
from pypsa_app.backend.services.charts.encoding import FOLDED
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.quantity import format_number, scale_for
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources import compare, compare_measure
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from tests.charts.helpers import render_spec

if TYPE_CHECKING:
    from tests.statistics.fixtures import Fixture, FixtureStore


def render(
    fixture: Fixture, form: str, n: int | None = None, **query: Any
) -> dict[str, Any]:
    records = fixture.records[:n] if n else fixture.records
    networks = fixture.networks[:n] if n else fixture.networks
    return render_spec("compare", query, records, networks, form).model_dump()


def bars(spec: dict[str, Any]) -> dict[str, list[float | None]]:
    return {
        s["name"]: s["data"]
        for s in spec["option"]["series"]
        if s["type"] == "bar" and s.get("role") is None
    }


def totals(spec: dict[str, Any]) -> list[float]:
    (series,) = [s for s in spec["option"]["series"] if s.get("role") == "total"]
    return [d["value"] if isinstance(d, dict) else d for d in series["data"]]


@pytest.fixture(scope="module")
def scenarios(stats_fixtures: FixtureStore) -> Fixture:
    return stats_fixtures.get("scenarios")


def test_registered_with_five_forms_up_to_twelve_networks() -> None:
    assert "compare" in SOURCES
    assert set(FORMS["compare"]) == {"stacked", "delta", "dots", "lines", "scorecard"}
    assert all(
        rule.max_networks == COMPARE_MAX == 12 for rule in FORMS["compare"].values()
    )
    assert parse_definition("compare", None, {}, ["a", "b"]).form == "stacked"
    with pytest.raises(ChartRenderError, match="at most 12"):
        parse_definition("compare", "stacked", {}, [f"n{i}" for i in range(13)])


def test_one_network_compares_nothing(scenarios: Fixture) -> None:
    with pytest.raises(ChartRenderError, match="at least two networks"):
        render(scenarios, "stacked", n=1)


def test_stacked_keeps_the_given_order_and_sums_to_the_system_cost(
    scenarios: Fixture,
) -> None:
    spec = render(scenarios, "stacked", metric="system_cost", by="sector")
    assert spec["option"]["xAxis"]["data"] == scenarios.networks
    # a segment's hover is that sector alone
    assert spec["option"]["tooltip"] == {"trigger": "item"}
    assert spec["option"]["xAxis"]["dimension"] == "network"
    stacks = bars(spec)
    assert set(stacks) <= {"Power", "Heat", "Hydrogen", "Fuels", "Other"}
    for i, record in enumerate(scenarios.records):
        query = StatisticsQuery(metric="system_cost", networks=["x"])
        expected = float(compute_statistics(query, [record]).frame["value"].sum())
        drawn = sum(v or 0.0 for v in (data[i] for data in stacks.values()))
        assert drawn == pytest.approx(expected, rel=1e-9)


def test_cost_types_split_system_cost_into_capex_and_opex(scenarios: Fixture) -> None:
    spec = render(scenarios, "stacked", n=3, metric="system_cost", by="cost_type")
    stacks = bars(spec)
    assert set(stacks) == {"capital costs", "operational costs"}
    for i, record in enumerate(scenarios.records[:3]):
        total = sum(
            float(
                compute_statistics(StatisticsQuery(metric=m, networks=["x"]), [record])
                .frame["value"]
                .sum()
            )
            for m in ("capex", "opex")
        )
        assert sum(data[i] or 0.0 for data in stacks.values()) == pytest.approx(total)


def test_cost_type_is_system_cost_only(scenarios: Fixture) -> None:
    with pytest.raises(ChartRenderError, match="cost_type"):
        render(scenarios, "stacked", n=2, metric="capex", by="cost_type")


def test_shares_add_up_to_a_hundred(scenarios: Fixture) -> None:
    spec = render(
        scenarios,
        "stacked",
        metric="supply",
        by="carrier",
        bus_carrier="AC",
        relative="share",
    )
    assert spec["unit"] == "%"
    stacks = bars(spec)
    for i in range(len(scenarios.networks)):
        assert sum(data[i] or 0.0 for data in stacks.values()) == pytest.approx(100.0)
    # lines and the DC link move electricity, they supply none of it
    assert not {"AC", "DC"} & set(stacks)


def test_emissions_fall_with_the_co2_price(scenarios: Fixture) -> None:
    spec = render(scenarios, "stacked", metric="emissions", by="carrier")
    net = (
        totals(spec)
        if any(s.get("role") == "total" for s in spec["option"]["series"])
        else [
            sum(v or 0.0 for v in col) for col in zip(*bars(spec).values(), strict=True)
        ]
    )
    assert net[0] > net[-1] > 0
    assert spec["unit"] == "t_co2"


def test_delta_drops_the_reference_and_nets_the_change(scenarios: Fixture) -> None:
    spec = render(scenarios, "delta", metric="system_cost", by="sector")
    assert spec["option"]["xAxis"]["data"] == scenarios.networks[1:]
    base = render(scenarios, "stacked", metric="system_cost", by="sector")
    base_totals = [
        sum(v or 0.0 for v in col) for col in zip(*bars(base).values(), strict=True)
    ]
    changes = totals(spec)
    for i, change in enumerate(changes, start=1):
        assert change == pytest.approx(base_totals[i] - base_totals[0], rel=1e-6)


def test_delta_over_two_is_a_waterfall_landing_on_the_other_total(
    scenarios: Fixture,
) -> None:
    spec = render(scenarios, "delta", n=2, metric="emissions", by="carrier")
    base, step = spec["option"]["series"]
    assert (base["role"], step["role"]) == ("base", "step")
    first, *steps, last = step["data"]
    assert first["total"]
    assert last["total"]
    assert first["delta"] + sum(s["delta"] for s in steps) == pytest.approx(
        last["delta"], rel=1e-6
    )
    # each step stands on the running total
    running = first["delta"]
    for footing, item in zip(base["data"][1:-1], steps, strict=True):
        assert footing == pytest.approx(min(running, running + item["delta"]))
        running += item["delta"]


def _bridge(start: float, steps: list[float], end: float) -> dict[str, Any]:
    drawn = compare_compiler.waterfall(
        ("a", start),
        [(f"g{i}", d) for i, d in enumerate(steps)],
        ("b", end),
        compare_compiler.Groups([f"g{i}" for i in range(len(steps))], "sector"),
        "EUR",
    )
    assert drawn is not None
    return drawn.option


def test_a_waterfall_of_small_steps_breaks_its_axis_under_them() -> None:
    # project 6: 164.19 bn to 160.81 bn in steps of a few bn
    option = _bridge(164.19e9, [-2.07e9, -1.01e9, -0.33e9, 0.03e9], 160.81e9)
    (cut,) = option["yAxis"]["breaks"]
    base = option["series"][0]["data"]
    assert 0 < cut["start"] < cut["end"] < 160.81e9
    # the break never swallows a step's foot, so every step is drawn whole
    assert all(foot > cut["end"] for foot in base[1:-1])


@pytest.mark.parametrize(
    ("start", "steps", "end"),
    [
        (10.0, [15.0, 5.0], 30.0),  # the steps are the story: zero stays
        (2.0, [-1.0, -0.5], 0.5),  # a total near zero
    ],
)
def test_a_waterfall_keeps_zero_when_its_steps_are_not_small(
    start: float, steps: list[float], end: float
) -> None:
    assert "breaks" not in _bridge(start, steps, end)["yAxis"]


def test_reference_by_network_id(scenarios: Fixture) -> None:
    ref = scenarios.networks[2]
    spec = render(scenarios, "delta", n=4, metric="system_cost", reference=ref)
    assert ref not in spec["option"]["xAxis"]["data"]
    with pytest.raises(ChartRenderError, match="none of the chart's networks"):
        render(scenarios, "delta", n=4, metric="system_cost", reference="nowhere")


def test_percent_change_is_against_the_reference_total(scenarios: Fixture) -> None:
    spec = render(
        scenarios, "delta", n=3, metric="system_cost", relative="percent_change"
    )
    assert spec["unit"] == "%"
    assert all(-100 < t < 100 for t in totals(spec))


def test_fold_keeps_the_largest_and_sums_the_rest(scenarios: Fixture) -> None:
    spec = render(scenarios, "stacked", metric="system_cost", by="carrier", fold=3)
    names = list(bars(spec))
    assert names[-1] == FOLDED
    assert len(names) == 4
    assert any("summed as Other" in note for note in spec["notes"])


def test_panels_get_their_own_axes_titles_and_legends(scenarios: Fixture) -> None:
    spec = render(
        scenarios,
        "stacked",
        n=3,
        metric="energy_balance",
        by="carrier",
        panels="sector",
    )
    option = spec["option"]
    titles = [t["text"] for t in option["title"]]
    assert titles[0] == "Power"
    assert len(option["grid"]) == len(titles) == len(option["yAxis"])
    assert all("min" not in axis for axis in option["yAxis"])
    assert isinstance(option["legend"], list)
    # a balance nets to zero: no diamond on its baseline
    assert not [s for s in option["series"] if s.get("role") == "total"]
    assert spec["height"] > 360


def test_capacity_counts_the_output_side_and_no_store(scenarios: Fixture) -> None:
    spec = render(scenarios, "stacked", n=2, metric="optimal_capacity", by="carrier")
    stacks = bars(spec)
    assert "H2 Store" not in stacks
    assert all(v is None or v > 0 for data in stacks.values() for v in data)
    storage = render(
        scenarios,
        "stacked",
        n=2,
        metric="optimal_capacity",
        by="carrier",
        storage=True,
        components=["StorageUnit", "Store"],
    )
    assert "H2 Store" in bars(storage)


def test_intensive_metrics_refuse_the_bar_forms(scenarios: Fixture) -> None:
    with pytest.raises(ChartRenderError, match="dots form"):
        render(scenarios, "stacked", n=2, metric="prices", by="bus_carrier")
    with pytest.raises(ChartRenderError, match="not summed into sectors"):
        render(scenarios, "dots", n=2, metric="prices", by="sector")


def test_dots_put_a_dot_per_scenario_on_each_row(scenarios: Fixture) -> None:
    spec = render(scenarios, "dots", metric="prices", by="bus_carrier")
    option = spec["option"]
    rows = option["yAxis"]["data"]
    assert set(rows) == {"AC", "urban central heat", "H2", "gas"}
    dots = [s for s in option["series"] if s.get("role") == "scenario"]
    assert [s["name"] for s in dots] == scenarios.networks
    assert all(len(s["data"]) == len(rows) for s in dots)
    (rule,) = [s for s in option["series"] if s.get("role") == "range"]
    assert len(rule["markLine"]["data"]) == len(rows)


def test_dots_change_leave_out_the_reference(scenarios: Fixture) -> None:
    spec = render(
        scenarios,
        "dots",
        n=3,
        metric="capacity_factor",
        by="carrier",
        relative="change",
    )
    names = [s["name"] for s in spec["option"]["series"] if s.get("role") == "scenario"]
    assert names == scenarios.networks[1:3]


def test_lines_sort_each_scenario_into_a_duration_curve(scenarios: Fixture) -> None:
    spec = render(scenarios, "lines", n=3, metric="prices", bus_carrier="AC", by="none")
    lines = spec["option"]["series"]
    assert [s["name"] for s in lines] == scenarios.networks[:3]
    for s in lines:
        values = [v for _x, v in s["data"]]
        assert values == sorted(values, reverse=True)
        assert 0 < s["data"][0][0] < s["data"][-1][0] < 100


def test_lines_refuse_a_price_over_several_bus_carriers(scenarios: Fixture) -> None:
    with pytest.raises(ChartRenderError, match="filter bus_carrier to one"):
        render(scenarios, "lines", n=2, metric="prices", by="none")


def test_horizons_are_ordinal(stats_fixtures: FixtureStore) -> None:
    horizons = stats_fixtures.get("horizons")
    spec = render(horizons, "lines", metric="prices", bus_carrier="AC", by="none")
    assert spec["ordinal"] is True
    scenarios = stats_fixtures.get("scenarios")
    assert not render(scenarios, "stacked", n=2)["ordinal"]


def test_scorecard_rows_read_in_one_scale_each(scenarios: Fixture) -> None:
    spec = render(scenarios, "scorecard", n=4)
    option = spec["option"]
    rows = option["yAxis"]["data"]
    names = [r["value"] if isinstance(r, dict) else r for r in rows]
    assert names[:2] == ["System cost", "Net CO2 emissions"]
    (series,) = option["series"]
    cells = [c for c in series["data"] if c["indicator"] == "Net CO2 emissions"]
    unit = rows[1]["unit"]
    divisor, lettered = scale_for(max(abs(c["raw"]) for c in cells), "t_co2")
    assert unit == lettered
    for cell in cells:
        assert cell["label"]["formatter"] == format_number(cell["raw"] / divisor)
    # emissions fall with the price: blue (better, the low end) right of the reference
    assert [c["value"][2] for c in cells][1:] == sorted(
        [c["value"][2] for c in cells][1:], reverse=True
    )
    assert all(c["value"][2] < 0 for c in cells[1:])


def test_unsolved_network_is_refused_by_name(
    stats_fixtures: FixtureStore,
) -> None:
    solved = stats_fixtures.get("scenarios")
    with pytest.raises(ChartRenderError, match="not solved"):
        render_spec(
            "compare",
            {"metric": "system_cost"},
            [solved.records[0], _unsolved(stats_fixtures)],
            [solved.networks[0], "unsolved"],
            "stacked",
        )


def _unsolved(stats_fixtures: FixtureStore):
    import pypsa

    from pypsa_app.backend.kernel.record import write_network_record

    n = pypsa.Network()
    n.set_snapshots(range(2))
    n.add("Carrier", "AC")
    n.add("Bus", "b", carrier="AC")
    path = stats_fixtures.root / "unsolved-compare"
    if not path.exists():
        write_network_record(n, path)
    return path


def test_a_balance_and_a_share_carry_no_totals(scenarios: Fixture) -> None:
    balance = render(scenarios, "stacked", n=3, metric="energy_balance", by="carrier")
    assert not [s for s in balance["option"]["series"] if s.get("role") == "total"]
    share = render(
        scenarios, "stacked", n=3, metric="supply", by="carrier", relative="share"
    )
    assert not [s for s in share["option"]["series"] if s.get("role") == "total"]
    assert share["option"]["yAxis"]["max"] == 100


def test_an_all_positive_stack_letters_a_bare_total(scenarios: Fixture) -> None:
    spec = render(scenarios, "stacked", n=3, metric="capex", by="carrier")
    (total,) = [s for s in spec["option"]["series"] if s.get("role") == "total"]
    assert total["bare"] is True
    assert total["symbol"] == "circle"
    assert total["label"]["show"] is True


def test_a_network_without_the_filtered_carrier_counts_as_none(
    scenarios: Fixture,
) -> None:
    spec = render(
        scenarios,
        "stacked",
        n=2,
        metric="energy_balance",
        by="carrier",
        bus_carrier=["H2", "no such carrier"],
    )
    assert bars(spec)


def test_a_network_without_the_asked_capacity_compares_as_zero(
    scenarios: Fixture,
) -> None:
    # an earth network with no line at all: its capacity frame is empty, and
    # the carbon filter keeps it a frame of no rows, not of no columns
    raw = pd.DataFrame({"bus_carrier": [], "carrier": [], "value": []})
    query = CompareQuery(metric="optimal_capacity", by="carrier")
    profile = record_profile(scenarios.records[0])
    measured = compare_measure._placed(
        query, profile, raw, "MW", scenarios.records[:1], []
    )
    assert measured.rows.empty


def test_groups_under_float_noise_are_left_out_before_the_fold() -> None:
    # a transport panel where the aviation and shipping balances net to 1e-8
    values = {
        "EV": [1e8, 1.1e8],
        "oil": [-9e7, -1e8],
        "rail": [2e6, 3e6],
        "bus": [1e6, 1e6],
        "tram": [5e5, 5e5],
        "kerosene": [3e-8, -1e-8],
        "methanol": [2e-8, 4e-8],
    }
    frame = pd.DataFrame(
        {
            "network": ["a", "b"] * len(values),
            "panel": ["Transport"] * (2 * len(values)),
            "group": [g for g in values for _ in range(2)],
            "sector": ["Transport"] * (2 * len(values)),
            "value": [v for vs in values.values() for v in vs],
        }
    )
    notes: list[str] = []
    params = CompareQuery(metric="energy_balance", by="carrier", fold=4)
    out = compare._fold(frame, params, "stacked", notes)
    assert sorted(out["group"].unique()) == ["EV", "bus", "oil", "rail", "tram"]
    assert notes == ["Transport: 2 groups left out, float noise"]
    # the fold counts what is left: the two smallest real supplies fold
    notes.clear()
    params = CompareQuery(metric="energy_balance", by="carrier", fold=2)
    out = compare._fold(frame, params, "stacked", notes)
    assert sorted(out["group"].unique()) == ["EV", FOLDED, "oil", "rail"]
    assert out.loc[out["group"] == FOLDED, "value"].tolist() == [1.5e6, 1.5e6]
    assert notes == [
        "Transport: 2 groups left out, float noise",
        "Transport: 2 smaller groups summed as Other",
    ]


def test_fold_keeps_a_carrier_large_in_one_scenario_of_six() -> None:
    # geothermal serves two scenarios of six; summed over the set it loses to
    # a carrier of a third its size present everywhere, by its largest it wins
    rows = []
    for n in "abcdef":
        rows += [(n, "wind", 2e8), (n, "biomass", 3e7), (n, "solar", 2e7)]
        rows.append((n, "geothermal", 1e8 if n in "ef" else 0.0))
    frame = pd.DataFrame(rows, columns=["network", "group", "value"]).assign(
        panel="Heat", sector="Heat"
    )
    notes: list[str] = []
    params = CompareQuery(metric="energy_balance", by="carrier", fold=2)
    out = compare._fold(frame, params, "stacked", notes)
    assert sorted(out["group"].unique()) == [FOLDED, "geothermal", "wind"]
    assert notes == ["Heat: 2 smaller groups summed as Other"]


def test_fold_keeps_each_side_apart_so_loads_leave_the_supply_slots() -> None:
    # three loads and eight supplies: a fold of six keeps every load and six
    # supplies, not three loads and three supplies
    loads = {"heat100": -9e7, "heat200": -2e7, "heat500": -5e7}
    supplies = {
        "heat pump": 8e7,
        "gas": 5e7,
        "geothermal": 4e7,
        "biomass": 2e7,
        "hydrogen": 1e7,
        "electric": 5e6,
        "oil": 1e6,
        "coal": 5e5,
    }
    rows = [
        (n, g, v * (1.0 if n == "a" else 0.9))
        for n in "ab"
        for g, v in {**loads, **supplies}.items()
    ]
    frame = pd.DataFrame(rows, columns=["network", "group", "value"]).assign(
        panel="Industry", sector="Industry"
    )
    notes: list[str] = []
    params = CompareQuery(metric="energy_balance", by="carrier", fold=6)
    out = compare._fold(frame, params, "stacked", notes)
    kept = set(out["group"].unique())
    assert set(loads) <= kept
    assert kept & set(supplies) == set(supplies) - {"oil", "coal"}
    assert out.loc[out["group"] == FOLDED, "value"].tolist() == [1.5e6, 1.35e6]
    assert notes == ["Industry: 2 smaller groups summed as Other"]


def test_a_change_under_float_noise_is_no_step() -> None:
    # a 4e-9 t difference on a 400 Mt total is the summation order
    frame = pd.DataFrame(
        {
            "network": ["a", "a", "b", "b"],
            "panel": [""] * 4,
            "group": ["oil", "kerosene", "oil", "kerosene"],
            "sector": ["Fuels"] * 4,
            "value": [4e8, 2e6, 1e8, 2e6 + 3.7e-9],
        }
    )
    out, _units = compare._changes(frame, {"": "t"}, ["a", "b"], "a", "change")
    assert list(out["group"]) == ["oil"]
