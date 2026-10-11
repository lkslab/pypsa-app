"""The generic statistics recipe: encoding, compilers and the registry entry point."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.charts.encoding import (
    MAX_SERIES,
    assign_encoding,
)
from pypsa_app.backend.services.charts.registry import (
    RECIPES,
    UnknownRecipeError,
    get_recipe,
    recipe_infos,
    render_recipe,
)
from pypsa_app.backend.services.charts.spec import ENGINE_SALT, ChartRenderError
from pypsa_app.backend.services.statistics.query import (
    StatisticsFrame,
    StatisticsQuery,
)

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


def render(store: FixtureStore, fixture: str, params: dict[str, Any]) -> dict[str, Any]:
    f = store.get(fixture)
    return render_recipe("statistics", params, f.records, f.networks).model_dump()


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


def test_three_dimensions_refused_naming_the_leftover(
    stats_fixtures: FixtureStore,
) -> None:
    with pytest.raises(ChartRenderError, match="network") as raised:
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
    with pytest.raises(ChartRenderError, match="bus_carrier"):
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
    data, enc = assign_encoding(*synthetic(frame, groupby=["carrier"]))
    assert list(data["value"]) == [3.0]
    assert enc.x == "carrier"
    assert enc.series is None


def test_component_kept_when_grouped() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Link"],
            "carrier": ["gas", "gas"],
            "value": [1.0, 2.0],
        }
    )
    data, enc = assign_encoding(*synthetic(frame, groupby=False))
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
    with pytest.raises(
        ChartRenderError, match="add component to groupby or filter components"
    ):
        assign_encoding(
            *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
        )


def test_capacity_factor_single_component_is_fine() -> None:
    frame = pd.DataFrame(
        {
            "component": ["Generator", "Generator"],
            "carrier": ["gas", "wind"],
            "value": [0.5, 0.2],
        }
    )
    data, _ = assign_encoding(
        *synthetic(frame, metric="capacity_factor", groupby=["carrier"])
    )
    assert len(data) == 2


def test_empty_frame_refused() -> None:
    frame = pd.DataFrame({"carrier": pd.Series([], dtype="string"), "value": []})
    with pytest.raises(ChartRenderError, match="drop_zero=false"):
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
    with pytest.raises(ChartRenderError, match="filter bus"):
        assign_encoding(*synthetic(frame, groupby=["carrier", "bus"]))


def test_salt_unchanged_by_param_order(stats_fixtures: FixtureStore) -> None:
    one = {"metric": "installed_capacity", "groupby": ["carrier"], "kind": "bar"}
    two = dict(reversed(list(one.items())))
    assert render(stats_fixtures, "ac_dc_meshed", one) == render(
        stats_fixtures, "ac_dc_meshed", two
    )
    assert ENGINE_SALT == "1"


def test_registry_lists_statistics_and_refuses_unknown() -> None:
    assert next(iter(RECIPES)) == "statistics"
    assert get_recipe("statistics").lint is True
    (info,) = [i for i in recipe_infos() if i.name == "statistics"]
    assert "kind" in info.params_schema["properties"]
    with pytest.raises(UnknownRecipeError, match="statistics"):
        get_recipe("nope")


def test_render_recipe_validates_params_and_network_count(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    with pytest.raises(ChartRenderError, match="kind"):
        render_recipe(
            "statistics", {"metric": "installed_capacity"}, f.records, f.networks
        )
    with pytest.raises(ChartRenderError, match="at least one network"):
        render_recipe(
            "statistics", {"metric": "installed_capacity", "kind": "bar"}, [], []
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
    assert spec["encoding"] == {"x": "step", "series": "bus_carrier", "time": True}
