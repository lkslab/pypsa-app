"""The statistics source: the encoding, the table payload of its six forms and
the registry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    CompareChart,
    StatisticsChart,
    TableChart,
)
from pypsa_app.backend.services.charts.encoding import (
    MAX_SERIES,
    assign_encoding,
)
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources import statistics as statistics_source
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsFrame
from tests.backend.services.charts.helpers import render_payload, synthetic
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import timed_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("comparison")


NO_TIME = 'needs a time axis: set groupby_time="none" or a step'
BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
    "groupby_time": "none",
}


def render(store: FixtureStore, fixture: str, params: dict[str, Any]) -> dict[str, Any]:
    """Render `params`, whose `kind` entry (if any) names the form."""
    query = {k: v for k, v in params.items() if k != "kind"}
    return render_form(store, fixture, params.get("kind"), query)


def render_form(
    store: FixtureStore, fixture: str, form: str | None, query: dict[str, Any]
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload("statistics", query, f.records, f.networks, form).model_dump()


def column(payload: dict[str, Any], name: str) -> list[Any]:
    """One column of the table payload, in row order."""
    data = payload["data"]
    at = data["columns"].index(name)
    return [row[at] for row in data["rows"]]


def encoding(**fields: Any) -> dict[str, Any]:
    return {
        "x": None,
        "series": None,
        "time": False,
        "facet": None,
        "series_specs": {},
        "reference_lines": [],
        "layout": "overlay",
        **fields,
    }


def test_capacity_bar_has_carrier_on_x_and_no_series(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    data = spec["data"]
    assert data["kind"] == "table"
    assert data["encoding"] == encoding(x="carrier")
    assert data["columns"] == ["carrier", "value"]
    carriers = column(spec, "carrier")
    assert len(carriers) == len(set(carriers))
    assert spec["unit"] == "MW"
    assert "gas" in spec["carriers"]
    assert set(spec["carriers"]) == set(carriers)


def test_two_network_comparison_gives_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render(
        stats_fixtures,
        "comparison",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["data"]["encoding"] == encoding(x="carrier", series="network")
    assert spec["data"]["columns"] == ["network", "carrier", "value"]
    assert set(column(spec, "network")) == set(f.networks)


def test_energy_balance_area_keeps_the_withdrawal_sign(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
            "kind": "area",
        },
    )
    assert spec["data"]["encoding"] == encoding(x="step", series="carrier", time=True)
    assert spec["data"]["columns"] == ["carrier", "step", "value"]
    rows = spec["data"]["rows"]
    load = [v for carrier, _, v in rows if carrier == "load"]
    assert load
    assert any(v is not None and v < 0 for v in load)


def test_snapshot_time_on_x(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "none",
            "kind": "line",
        },
    )
    assert spec["data"]["encoding"] == encoding(
        x="snapshot", series="carrier", time=True
    )
    stamps = column(spec, "snapshot")
    assert all(isinstance(t, str) and "T" in t for t in stamps)
    assert stamps[0] == pd.Timestamp(stamps[0]).isoformat()


def test_three_multi_valued_dimensions_refused_naming_the_leftover(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(UnprocessableError, match="network") as raised:
        render(
            stats_fixtures,
            "comparison",
            {
                "metric": "installed_capacity",
                "groupby": ["carrier", "bus_carrier"],
                "kind": "bar",
            },
        )
    assert "filter each down to one value" in raised.value.detail
    with pytest.raises(UnprocessableError, match="bus_carrier"):
        render(
            stats_fixtures,
            "ac_dc_meshed",
            {
                "metric": "installed_capacity",
                "groupby": ["carrier", "bus", "bus_carrier"],
                "kind": "bar",
            },
        )


def test_component_collapses_on_additive_metrics() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [1.0, 2.0],
        }
    )
    data, enc, _ = assign_encoding(*synthetic(frame, groupby=["carrier"]))
    assert list(data["value"]) == [3.0]
    assert enc.x == "carrier"
    assert enc.series is None


def test_component_kept_when_grouped() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "wind"],
            "value": [1.0, 2.0],
        }
    )
    data, enc, _ = assign_encoding(*synthetic(frame, groupby=False))
    assert len(data) == 2
    assert (enc.x, enc.series) == ("component", "carrier")


def test_capacity_factor_refuses_component_sum() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [0.5, 0.2],
        }
    )
    with pytest.raises(UnprocessableError, match="set groupby=false") as raised:
        assign_encoding(
            *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
        )
    assert "filter components down to one" in raised.value.detail
    assert "add component" not in raised.value.detail


def test_capacity_factor_single_component_is_fine() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Generator"],
            "carrier": ["gas", "wind"],
            "value": [0.5, 0.2],
        }
    )
    data, _, _ = assign_encoding(
        *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
    )
    assert len(data) == 2


def test_single_valued_dimensions_do_not_count_and_become_notes() -> None:
    frame = pd.DataFrame(
        {
            "network": ["a", "a", "b", "b"],
            "snapshot": pd.to_datetime(["2025-01-01", "2025-01-02"] * 2),
            "bus_carrier": ["AC"] * 4,
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    data, enc, notes = assign_encoding(*synthetic(frame, groupby=["bus_carrier"]))
    assert (enc.x, enc.series, enc.time) == ("snapshot", "network", True)
    assert "bus_carrier" not in data.columns
    assert notes == ["bus_carrier: AC"]


def test_all_single_valued_frame_keeps_an_x() -> None:
    frame = pd.DataFrame(
        {"carrier": ["gas"], "bus": ["b0"], "value": [1.0]},
    )
    data, enc, notes = assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))
    assert enc.x == "bus"
    assert enc.series is None
    assert "bus" in data.columns
    assert notes == ["carrier: gas"]


def test_empty_frame_refused() -> None:
    frame = pd.DataFrame({"carrier": pd.Series([], dtype="string"), "value": []})
    with pytest.raises(UnprocessableError, match="drop_zero=false"):
        assign_encoding(*synthetic(frame, groupby=["carrier"]))


def test_too_many_series_refused_naming_dimension() -> None:
    n = MAX_SERIES + 1
    frame = pd.DataFrame(
        {
            "carrier": ["a"] * n + ["b"] * n,
            "bus": [f"c{i}" for i in range(n)] * 2,
            "value": 1.0,
        }
    )
    with pytest.raises(UnprocessableError, match="filter bus"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))


def test_param_order_does_not_change_the_payload(stats_fixtures: FixtureStore) -> None:
    one = {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"}
    two = dict(reversed(list(one.items())))
    assert render(stats_fixtures, "ac_dc_meshed", one) == render(
        stats_fixtures, "ac_dc_meshed", two
    )


def test_registry_lists_statistics_with_its_six_forms() -> None:
    assert next(iter(SOURCES)) == "statistics"
    assert list(StatisticsChart.FORMS) == [
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
        "heatmap",
    ]
    assert {n for n, r in StatisticsChart.FORMS.items() if r.needs_time} == {
        "duration_curve",
        "heatmap",
    }
    assert "kind" not in StatisticsChart.model_fields


def test_a_missing_form_draws_the_bar_table(stats_fixtures: FixtureStore) -> None:
    spec = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        None,
        {"metric": "installed_capacity", "groupby": ["carrier"]},
    )
    assert spec == render_form(
        stats_fixtures,
        "ac_dc_meshed",
        "bar",
        {"metric": "installed_capacity", "groupby": ["carrier"]},
    )


@pytest.mark.parametrize(
    "metric", ["installed_capacity", "optimal_capacity", "expanded_capacity", "capex"]
)
def test_old_capacity_kinds_map_to_bars(
    stats_fixtures: FixtureStore, metric: str
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": metric, "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["data"]["encoding"]["x"] == "carrier"


def test_old_energy_balance_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
            "kind": "area",
        },
    )
    assert spec["data"]["encoding"] == encoding(x="step", series="carrier", time=True)


def test_old_transmission_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "transmission", "groupby": ["carrier"], "step": "D", "kind": "line"},
    )
    assert spec["data"]["encoding"]["x"] == "step"


def test_old_marginal_price_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {
            "metric": "prices",
            "groupby": ["bus_carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "mean",
            "step": "D",
            "kind": "line",
        },
    )
    assert spec["data"]["encoding"] == encoding(x="step", time=True)
    assert spec["notes"] == ["bus_carrier: AC"]


# --- duration curve and heatmap forms ----------------------------------------


def test_duration_curve_rows_are_the_unsorted_time_rows(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    assert spec["data"]["encoding"] == encoding(
        x="snapshot", series="carrier", time=True
    )
    assert spec["data"]["columns"] == ["carrier", "snapshot", "value"]
    rows = spec["data"]["rows"]
    per_carrier: dict[str, list[str]] = {}
    for carrier, stamp, _ in rows:
        per_carrier.setdefault(carrier, []).append(stamp)
    assert per_carrier
    for stamps in per_carrier.values():
        # chronological, as the engine returned them: the client sorts by value
        assert stamps == sorted(stamps)
        assert len(stamps) == len(set(stamps))


def test_duration_marks_become_reference_lines_in_order(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    marks = {"mean": True, "above": [100, 200], "below": [10]}
    payload = render_payload(
        "statistics", BALANCE, f.records, f.networks, "duration_curve", marks=marks
    )
    lines = payload.model_dump()["data"]["encoding"]["reference_lines"]
    assert [(ln["value"], ln["share"]) for ln in lines] == [
        ("mean", None),
        (100, "above"),
        (200, "above"),
        (10, "below"),
    ]


def test_duration_without_marks_has_no_reference_lines(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    assert spec["data"]["encoding"]["reference_lines"] == []


def test_duration_multi_network_keeps_the_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    # network + snapshot + a retained single-valued bus_carrier: refused
    # before single-valued dimensions stopped counting against the slots.
    spec = render_form(
        stats_fixtures,
        "comparison",
        "duration_curve",
        {**BALANCE, "groupby": ["bus_carrier"]},
    )
    assert spec["data"]["encoding"] == encoding(
        x="snapshot", series="network", time=True
    )
    assert len(set(column(spec, "network"))) == 2
    assert "bus_carrier: AC" in spec["notes"]


def test_duration_curve_refuses_a_series_without_values(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2030-01-01", "2030-01-02"] * 2),
            "carrier": ["wind", "wind", "gas", "gas"],
            "value": [1.0, 2.0, float("nan"), float("nan")],
        }
    )
    monkeypatch.setattr(
        statistics_source,
        "compute_statistics",
        lambda _q, _r: StatisticsFrame(frame, "MWh", ("snapshot", "carrier")),
    )
    with pytest.raises(UnprocessableError) as raised:
        render_form(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    assert raised.value.detail == "series 'gas' has no values to sort"


def test_price_duration_keeps_zero_and_skips_undefined_scenarios(
    tmp_path: Path,
) -> None:
    n = timed_network()
    n.add("Bus", "grid", carrier="AC")
    n.add("Generator", "supply", bus="grid", carrier="wind", p_nom=10)
    n.add("Load", "demand", bus="grid")
    n.set_scenarios({"available": 0.5, "empty": 0.5})
    n.generators_t.p = pd.DataFrame(
        {("available", "supply"): [1.0, 1.0], ("empty", "supply"): [0.0, 0.0]},
        index=n.snapshots,
    )
    n.loads_t.p = pd.DataFrame(
        {("available", "demand"): [1.0, 1.0], ("empty", "demand"): [0.0, 0.0]},
        index=n.snapshots,
    )
    n.buses_t.marginal_price = pd.DataFrame(
        {("available", "grid"): [0.0, 20.0], ("empty", "grid"): [0.0, 20.0]},
        index=n.snapshots,
    )
    for frame in (n.generators_t.p, n.loads_t.p, n.buses_t.marginal_price):
        frame.columns = frame.columns.set_names(["scenario", "name"])
    record = tmp_path / "n.record"
    write_network_record(n, record)
    spec = render_payload(
        "statistics",
        {
            "metric": "prices",
            "weighting": "load",
            "step": "snapshot",
            "drop_zero": False,
        },
        [record],
        ["n"],
        "duration_curve",
    ).model_dump()
    assert column(spec, "value") == [0.0, 20.0]
    assert "scenario: available" in spec["notes"]


def test_heatmap_cell_count_is_steps_times_members(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        "heatmap",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "D",
        },
    )
    assert spec["data"]["columns"] == ["carrier", "step", "value"]
    assert spec["data"]["encoding"] == encoding(x="step", series="carrier", time=True)
    steps = set(column(spec, "step"))
    members = set(column(spec, "carrier"))
    assert members
    # unpivoted: one row per (step, member), the client builds the grid
    assert len(spec["data"]["rows"]) == len(steps) * len(members)
    values = [v for v in column(spec, "value") if v is not None]
    assert min(values) < 0 < max(values)


@pytest.mark.parametrize("form", ["duration_curve", "heatmap"])
@pytest.mark.parametrize("extra", [{}, {"groupby_time": "none"}])
def test_static_metric_refused_up_front(
    stats_fixtures: FixtureStore, form: str, extra: dict[str, Any]
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_form(
            stats_fixtures,
            "ac_dc_meshed",
            form,
            {"metric": "installed_capacity", "groupby": ["carrier"], **extra},
        )
    assert raised.value.detail == (
        "installed_capacity has no time axis; chart a time-resolved metric instead"
    )


@pytest.mark.parametrize("form", ["duration_curve", "heatmap"])
def test_time_axis_refusal_precedes_dimension_refusal(
    stats_fixtures: FixtureStore, form: str
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_form(
            stats_fixtures,
            "comparison",
            form,
            {"metric": "energy_balance", "groupby": ["carrier"]},
        )
    assert raised.value.detail == NO_TIME


FACET_CAPACITY: dict[str, Any] = {"metric": "optimal_capacity", "groupby": ["carrier"]}


def render_facet(
    store: FixtureStore,
    fixture: str,
    form: str,
    query: dict[str, Any],
    facet: str | None,
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload(
        "statistics", query, f.records, f.networks, form, facet
    ).model_dump()


def test_two_networks_faceted_by_network_keep_the_network_column(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render_facet(
        stats_fixtures, "comparison", "stacked_bar", FACET_CAPACITY, "network"
    )
    assert spec["data"]["encoding"] == encoding(x="carrier", facet="network")
    assert spec["data"]["columns"] == ["network", "carrier", "value"]
    assert set(column(spec, "network")) == set(f.networks)


def test_carrier_facet_with_a_second_groupby_draws_it_as_x(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_facet(
        stats_fixtures,
        "storage_hvdc",
        "stacked_bar",
        {"metric": "optimal_capacity", "groupby": ["carrier", "bus_carrier"]},
        "carrier",
    )
    assert spec["data"]["encoding"] == encoding(x="bus_carrier", facet="carrier")
    panels = set(column(spec, "carrier"))
    assert len(panels) > 1
    # the carrier styles cover the faceted carriers
    assert panels <= set(spec["carriers"])


def test_a_facet_outside_the_groupby_is_refused_naming_the_dimensions(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_facet(
            stats_fixtures, "storage_hvdc", "bar", FACET_CAPACITY, "bus_carrier"
        )
    detail = raised.value.detail
    assert "facet 'bus_carrier' is not a dimension of this statistic" in detail
    assert "carrier" in detail
    assert detail.endswith("add bus_carrier to groupby to facet by it")


def test_a_structural_facet_advises_more_networks(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        render_facet(stats_fixtures, "storage_hvdc", "bar", FACET_CAPACITY, "network")
    detail = raised.value.detail
    assert "groupby" not in detail
    assert detail.endswith("select more networks to facet by it")


def test_a_third_dimension_without_a_facet_suggests_one() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "a", "b", "b"],
            "bus": ["x", "y", "x", "y"],
            "bus_carrier": ["p", "q", "p", "q"],
            "snapshot": ["t"] * 4,
            "value": 1.0,
        }
    )
    with pytest.raises(UnprocessableError, match=r"; or facet by one of them$"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus", "bus_carrier"]))


def test_a_facet_sets_the_column_aside_before_the_axis_rule() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "a", "b"],
            "bus": ["x", "x", "y", "y"],
            "bus_carrier": ["p", "p", "p", "p"],
            "value": 1.0,
        }
    )
    data, enc, _ = assign_encoding(
        *synthetic(frame, groupby=["carrier", "bus", "bus_carrier"]), facet="bus"
    )
    assert enc.facet == "bus"
    assert (enc.x, enc.series) == ("carrier", None)
    assert "bus" in data.columns


def test_the_beyond_two_refusal_with_a_facet_does_not_repeat_the_suggestion() -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["a", "b", "a", "b"],
            "bus": ["1", "2", "1", "2"],
            "bus_carrier": ["1", "1", "2", "2"],
            "country": ["1", "2", "2", "1"],
            "value": 1.0,
        }
    )
    with pytest.raises(UnprocessableError) as raised:
        assign_encoding(
            *synthetic(frame, groupby=["carrier", "bus", "bus_carrier", "country"]),
            facet="carrier",
        )
    assert "beyond the two" in raised.value.detail
    assert "facet by one of them" not in raised.value.detail


def test_facet_form_table_marks_the_five_cartesian_forms() -> None:
    assert {n for n, r in StatisticsChart.FORMS.items() if r.facets} == {
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
    }
    assert not any(
        r.facets
        for variant in CHART_VARIANTS
        if variant not in (StatisticsChart, CompareChart, TableChart)
        for r in variant.FORMS.values()
    )


def test_a_metric_note_reaches_the_payload_notes(stats_fixtures: FixtureStore) -> None:
    payload = render(
        stats_fixtures,
        "comparison",
        {"metric": "emissions", "groupby_time": "none"},
    )
    note = "emissions: carrier emission factors \u00d7 generator primary energy"
    assert payload["notes"].count(note) == 1
    assert payload["unit"] == "t_co2"
