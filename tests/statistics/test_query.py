"""`StatisticsQuery` validation: each refusal names the field."""

from __future__ import annotations

from typing import Any

import pytest

from pypsa_app.backend.services.statistics.groupers import known_groupers
from pypsa_app.backend.services.statistics.query import (
    COMPONENTS,
    STATIC_METRICS,
    StatisticsQuery,
    StatisticsQueryError,
    parse_query,
)

NET = "00000000-0000-0000-0000-000000000001"


def query(metric: str = "supply", **options: Any) -> StatisticsQuery:
    return StatisticsQuery(metric=metric, networks=[NET], **options)


def test_defaults() -> None:
    q = query()
    assert q.groupby is None
    assert q.groupby_time is None
    assert q.drop_zero is True
    assert q.weighting == "load"
    assert q.filters.at_port is None


def test_unknown_grouper_lists_the_known_ones() -> None:
    with pytest.raises(StatisticsQueryError) as err:
        query(groupby=["carrier", "nonsense"])
    assert err.value.status_code == 422
    assert "groupby" in err.value.detail
    assert "'nonsense'" in err.value.detail
    for name in known_groupers():
        assert name in err.value.detail


def test_sector_is_no_longer_a_grouper() -> None:
    with pytest.raises(StatisticsQueryError) as err:
        query(groupby=["sector"])
    assert "unknown grouper 'sector'" in err.value.detail
    known = err.value.detail.split("known groupers:")[1]
    assert "sector" not in known


def test_empty_groupby_is_refused_naming_the_field() -> None:
    with pytest.raises(StatisticsQueryError, match="groupby"):
        query(groupby=[])
    assert query(groupby=False).groupby is False


@pytest.mark.parametrize("metric", sorted(STATIC_METRICS))
@pytest.mark.parametrize("field", ["step", "groupby_time", "window"])
def test_static_metric_refuses_time_options(metric: str, field: str) -> None:
    value = {"step": "M", "groupby_time": "sum", "window": {"start": "2030-01-01"}}[
        field
    ]
    with pytest.raises(StatisticsQueryError, match=field):
        query(metric, **{field: value})


def test_system_cost_takes_step_and_window() -> None:
    q = query("system_cost", step="M", window={"start": "2030-01-01T00:00:00"})
    assert q.step == "M"


def test_system_cost_takes_groupby_time_and_cost_types() -> None:
    q = query("system_cost", groupby_time="mean", cost_types=["marginal_cost"])
    assert q.groupby_time == "mean"


def test_step_with_groupby_time_none_refused() -> None:
    with pytest.raises(StatisticsQueryError, match="step"):
        query("supply", step="M", groupby_time="none")
    query("supply", step="M", groupby_time="sum")


@pytest.mark.parametrize("metric", ["opex", "supply", "system_cost", "prices"])
def test_storage_only_on_capacity_metrics(metric: str) -> None:
    with pytest.raises(StatisticsQueryError, match="storage"):
        query(metric, storage=True)


@pytest.mark.parametrize(
    "metric", ["installed_capacity", "optimal_capacity", "expanded_capacity"]
)
def test_storage_allowed_on_capacity_metrics(metric: str) -> None:
    assert query(metric, storage=True).storage is True


def test_cost_types_only_on_opex_and_system_cost() -> None:
    query("opex", cost_types=["marginal_cost"])
    query("system_cost", cost_types=["spill_cost"])
    with pytest.raises(StatisticsQueryError, match="cost_types"):
        query("supply", cost_types=["marginal_cost"])


@pytest.mark.parametrize(
    ("metric", "direction", "ok"),
    [
        ("energy_balance", "supply", True),
        ("energy_balance", "withdrawal", True),
        ("energy_balance", "both", True),
        ("energy_balance", "input", False),
        ("revenue", "input", True),
        ("revenue", "output", True),
        ("revenue", "both", True),
        ("revenue", "supply", False),
        ("supply", "both", False),
    ],
)
def test_direction_is_the_metrics_own_set(
    metric: str,
    direction: str,
    ok: bool,  # noqa: FBT001
) -> None:
    if ok:
        assert query(metric, direction=direction).direction == direction
    else:
        with pytest.raises(StatisticsQueryError, match="direction"):
            query(metric, direction=direction)


def test_weighting_only_on_prices() -> None:
    assert query("prices", weighting="time").weighting == "time"
    with pytest.raises(StatisticsQueryError, match="weighting"):
        query("supply", weighting="time")


def test_prices_takes_the_per_bus_options_only() -> None:
    q = query(
        "prices",
        groupby=["bus_carrier", "country"],
        filters={"bus_carrier": ["AC", "DC"]},
    )
    assert q.groupby == ["bus_carrier", "country"]
    assert query("prices", groupby=["name"], groupby_time="none").groupby_time == "none"
    assert query("prices", groupby_time="mean").groupby_time == "mean"


def test_prices_none_refuses_a_grouper_but_name() -> None:
    with pytest.raises(StatisticsQueryError, match="groupby"):
        query("prices", groupby=["bus_carrier"], groupby_time="none")


@pytest.mark.parametrize(
    ("options", "field"),
    [
        ({"groupby_time": "sum"}, "groupby_time"),
        ({"groupby": ["bus"]}, "groupby"),
        ({"filters": {"carrier": "wind"}}, "filters.carrier"),
        ({"filters": {"at_port": 0}}, "filters.at_port"),
        ({"filters": {"components": ["Load"]}}, "filters.components"),
    ],
)
def test_prices_refusals_name_the_field(options: dict[str, Any], field: str) -> None:
    with pytest.raises(StatisticsQueryError, match=field):
        query("prices", **options)


def test_unknown_component_refused() -> None:
    with pytest.raises(StatisticsQueryError, match="Turbine"):
        query(filters={"components": ["Generator", "Turbine"]})
    for name in COMPONENTS:
        query(filters={"components": [name]})


@pytest.mark.parametrize("networks", [[], [NET] * 2, [str(i) for i in range(9)]])
def test_network_count_and_uniqueness(networks: list[str]) -> None:
    with pytest.raises((StatisticsQueryError, ValueError)):
        StatisticsQuery(metric="supply", networks=networks)


def test_up_to_eight_networks() -> None:
    assert (
        len(
            StatisticsQuery(
                metric="supply", networks=[str(i) for i in range(8)]
            ).networks
        )
        == 8
    )


def test_parse_query_turns_schema_errors_into_domain_errors() -> None:
    with pytest.raises(StatisticsQueryError, match="metric"):
        parse_query({"metric": "nonsense", "networks": [NET]})
    assert parse_query({"metric": "opex", "networks": [NET]}).metric == "opex"


@pytest.mark.parametrize("at_port", [-1, [0, -1]])
def test_negative_at_port_is_refused_naming_the_field(at_port: Any) -> None:
    with pytest.raises(StatisticsQueryError, match=r"filters\.at_port"):
        query("supply", filters={"at_port": at_port})


def test_query_is_the_shared_params_plus_networks() -> None:
    from agent_contract.statistics import StatisticsParams

    assert set(StatisticsQuery.model_fields) == {
        *StatisticsParams.model_fields,
        "networks",
    }
    assert issubclass(StatisticsQuery, StatisticsParams)
