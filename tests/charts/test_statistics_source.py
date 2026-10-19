"""The statistics source: encoding, compilers, its six forms and the registry."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING, Any, get_args

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import Encoding
from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.definition import FORMS, StatisticsForm
from pypsa_app.backend.services.charts.encoding import (
    MAX_SERIES,
    assign_encoding,
)
from pypsa_app.backend.services.charts.registry import SOURCES, source_infos
from pypsa_app.backend.services.charts.spec import ENGINE_SALT
from recordstats.query import StatisticsFrame, StatisticsQuery
from tests.charts.helpers import render_spec

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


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
    return render_spec("statistics", query, f.records, f.networks, form).model_dump()


def synthetic(
    frame: pd.DataFrame, **query: Any
) -> tuple[StatisticsFrame, StatisticsQuery]:
    dims = tuple(c for c in frame.columns if c != "value")
    metric = query.pop("metric", "installed_capacity")
    return (
        StatisticsFrame(frame=frame, unit="MW", dimensions=dims),
        StatisticsQuery(metric=metric, networks=["n"], **query),
    )


def test_capacity_bar_has_carrier_on_x_and_no_series(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["encoding"] == {"x": "carrier", "series": None, "time": False}
    (series,) = spec["option"]["series"]
    assert series["type"] == "bar"
    assert all(d["colorKey"]["dimension"] == "carrier" for d in series["data"])
    assert all(d["name"] == d["colorKey"]["value"] for d in series["data"])
    assert spec["unit"] == "MW"
    assert "gas" in spec["carriers"]
    assert "color" not in str(spec["option"]).lower().replace("colorkey", "").replace(
        "colorby", ""
    )


def test_two_network_comparison_gives_network_series(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render(
        stats_fixtures,
        "comparison",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["encoding"]["series"] == "network"
    keys = {s["colorKey"]["value"] for s in spec["option"]["series"]}
    assert keys == set(f.networks)
    assert {s["name"] for s in spec["option"]["series"]} == set(f.networks)
    assert {s["colorKey"]["dimension"] for s in spec["option"]["series"]} == {"network"}


def test_energy_balance_area_stacks_withdrawal_samesign(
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
    series = spec["option"]["series"]
    assert all(
        s["stack"] == "total" and s["stackStrategy"] == "samesign" for s in series
    )
    load = next(s for s in series if s["name"] == "load")
    assert any(v is not None and v < 0 for _, v in load["data"])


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
    assert spec["encoding"]["x"] == "snapshot"
    assert spec["encoding"]["time"] is True
    assert spec["option"]["xAxis"]["type"] == "time"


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


def test_param_order_does_not_change_the_spec(stats_fixtures: FixtureStore) -> None:
    one = {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"}
    two = dict(reversed(list(one.items())))
    assert render(stats_fixtures, "ac_dc_meshed", one) == render(
        stats_fixtures, "ac_dc_meshed", two
    )
    assert ENGINE_SALT == "4"


def test_registry_lists_statistics_with_its_six_forms() -> None:
    assert next(iter(SOURCES)) == "statistics"
    (info,) = [i for i in source_infos() if i.name == "statistics"]
    assert [f.name for f in info.forms] == list(get_args(StatisticsForm))
    assert {f.name for f in info.forms if f.needs_time} == {"duration_curve", "heatmap"}
    assert "kind" not in info.query_schema["properties"]
    assert set(FORMS["statistics"]) == set(get_args(StatisticsForm))


def test_a_missing_form_defaults_to_bar(stats_fixtures: FixtureStore) -> None:
    spec = render_form(
        stats_fixtures,
        "ac_dc_meshed",
        None,
        {"metric": "installed_capacity", "groupby": ["carrier"]},
    )
    assert (spec["source"], spec["form"]) == ("statistics", "bar")


def test_spec_data_is_the_encoded_frame(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"},
    )
    assert spec["data"]["columns"] == ["carrier", "value"]
    assert len(spec["data"]["rows"]) == len(spec["option"]["series"][0]["data"])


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
    assert spec["encoding"]["x"] == "carrier"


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
    assert spec["encoding"] == {"x": "step", "series": "carrier", "time": True}


def test_old_transmission_kind(stats_fixtures: FixtureStore) -> None:
    spec = render(
        stats_fixtures,
        "ac_dc_meshed",
        {"metric": "transmission", "groupby": ["carrier"], "step": "D", "kind": "line"},
    )
    assert spec["encoding"]["x"] == "step"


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
    assert spec["encoding"] == {"x": "step", "series": None, "time": True}
    assert spec["notes"] == ["bus_carrier: AC"]


# --- duration curve and heatmap forms ----------------------------------------


def test_duration_monotone_non_increasing_on_percent_grid(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render_form(stats_fixtures, "ac_dc_meshed", "duration_curve", BALANCE)
    series = spec["option"]["series"]
    assert series
    for s in series:
        xs = [x for x, _ in s["data"]]
        ys = [y for _, y in s["data"]]
        assert xs[0] == 0
        assert xs[-1] == 100
        assert len(xs) <= 500
        assert all(a >= b for a, b in pairwise(ys))
        assert s["colorKey"] == {"dimension": "carrier", "value": s["name"]}
    assert len({tuple(x for x, _ in s["data"]) for s in series}) == 1


def test_duration_multi_network_gives_per_network_series(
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
    series = spec["option"]["series"]
    assert len(series) == 2
    assert [s["colorKey"]["dimension"] for s in series] == ["network", "network"]
    assert spec["encoding"] == {"x": "snapshot", "series": "network", "time": True}
    assert "bus_carrier: AC" in spec["notes"]
    for s in series:
        ys = [y for _, y in s["data"]]
        assert all(a >= b for a, b in pairwise(ys))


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
    option = spec["option"]
    steps = option["xAxis"]["data"]
    members = option["yAxis"]["data"]
    assert members
    assert len(option["series"][0]["data"]) == len(steps) * len(members)
    vm = option["visualMap"]
    assert vm["colorKey"]["dimension"] == "value"
    assert vm["colorKey"]["value"] == "diverging"
    assert vm["min"] == -vm["max"]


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


def test_heatmap_time_steps_sorted() -> None:
    frame = pd.DataFrame(
        {
            "snapshot": pd.to_datetime(["2030-01-02", "2030-01-01", "2030-01-02"]),
            "carrier": ["a", "a", "b"],
            "value": [1.0, 2.0, 3.0],
        }
    )
    drawn = heatmap(frame, Encoding(x="snapshot", series="carrier", time=True), None)
    steps = drawn.option["xAxis"]["data"]
    assert steps == sorted(steps)
    assert len(steps) == 2


def test_heatmap_string_steps_keep_first_seen_order() -> None:
    frame = pd.DataFrame(
        {
            "step": ["t1", "t10", "t2", "t1"],
            "carrier": ["a", "a", "a", "b"],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    drawn = heatmap(frame, Encoding(x="step", series="carrier", time=True), None)
    assert drawn.option["xAxis"]["data"] == ["t1", "t10", "t2"]


FACET_CAPACITY: dict[str, Any] = {"metric": "optimal_capacity", "groupby": ["carrier"]}


def render_facet(
    store: FixtureStore,
    fixture: str,
    form: str,
    query: dict[str, Any],
    facet: str | None,
) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec(
        "statistics", query, f.records, f.networks, form, facet
    ).model_dump()


def test_two_networks_faceted_by_network_draw_two_titled_grids(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render_facet(
        stats_fixtures, "comparison", "stacked_bar", FACET_CAPACITY, "network"
    )
    option = spec["option"]
    assert len(option["grid"]) == 2
    assert [t["text"] for t in option["title"]] == list(f.networks)
    assert [t["labelKey"]["dimension"] for t in option["title"]] == ["network"] * 2
    assert spec["encoding"] == {"x": "carrier", "series": None, "time": False}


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
    assert spec["encoding"]["x"] == "bus_carrier"
    assert spec["encoding"]["series"] is None
    assert len(spec["option"]["grid"]) > 1
    # the carrier styles cover the faceted carriers
    titles = {t["text"] for t in spec["option"]["title"]}
    assert titles <= set(spec["carriers"])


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
    assert {n for n, r in FORMS["statistics"].items() if r.facets} == {
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
    }
    assert not any(
        r.facets
        for s, forms in FORMS.items()
        if s != "statistics"
        for r in forms.values()
    )
    (info,) = [i for i in source_infos() if i.name == "statistics"]
    assert {f.name for f in info.forms if f.facets} == {
        "bar",
        "stacked_bar",
        "line",
        "area",
        "duration_curve",
    }
