"""The map metrics and frames payloads and the plot totals equal the engine's numbers.

`network_map_metrics`, `network_map_frames` and the plot kinds read through
`compute_on_record`, so each number is checked against the engine asked the
same question directly, on the eur validator.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.map.frames import network_map_frames
from pypsa_app.backend.services.map.metrics import (
    branch_members,
    network_map_metrics,
)
from pypsa_app.backend.services.plots.service import render_plot
from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore

FIXTURE = "eur_validator"
BRANCHES = ["Line", "Link", "Transformer"]


@pytest.fixture(scope="module")
def record(stats_fixtures: FixtureStore) -> Path:
    return stats_fixtures.get(FIXTURE).records[0]


def _engine(record: Path, metric: str, **options: Any) -> pd.DataFrame:
    filters = {
        key: options.pop(key)
        for key in ("bus_carrier", "carrier", "components", "at_port")
        if key in options
    }
    query = StatisticsQuery.model_validate(
        {
            "metric": metric,
            "networks": ["n"],
            "filters": filters,
            "drop_zero": False,
            **options,
        }
    )
    return compute_statistics(query, [record]).frame


def _bus_side(
    record: Path, metric: str, carrier: str, dropped: list[str]
) -> dict[tuple[str, str], float]:
    frame = _engine(record, metric, bus_carrier=carrier, groupby=["bus", "carrier"])
    frame = frame[~frame["carrier"].isin(dropped)]
    summed = frame.groupby(["bus", "carrier"])["value"].sum()
    return {key: float(value) for key, value in summed.items()}


@pytest.mark.parametrize("carrier", [None, "H2"])
def test_map_metrics_buses_equal_the_engine(record: Path, carrier: str | None) -> None:
    body = network_map_metrics(record, carrier)
    resolved = body["carrier"]
    assert resolved is not None
    buses = body["buses"]
    keys = list(zip(buses["bus"], buses["carrier"], strict=True))
    dropped = body["transmission_carriers"]

    for metric, column in {
        "installed_capacity": "installed_capacity",
        "optimal_capacity": "optimal_capacity",
        "expanded_capacity": "expanded_capacity",
        "capex": "capex",
    }.items():
        expected = _bus_side(record, metric, resolved, dropped)
        actual = dict(zip(keys, buses[column], strict=True))  # type: ignore[arg-type]
        assert expected
        for key in set(expected) | set(actual):
            assert actual.get(key, 0.0) == pytest.approx(
                expected.get(key, 0.0), rel=1e-9, abs=1e-6
            ), (metric, key)
        nonzero = {k for k, v in expected.items() if abs(v) > 1e-6}
        assert nonzero <= set(actual), (metric, nonzero - set(actual))


def test_map_metrics_branches_equal_the_engine(record: Path) -> None:
    body = network_map_metrics(record, None)
    resolved = body["carrier"]
    branches = body["branches"]
    keys = list(zip(branches["component"], branches["name"], strict=True))
    assert keys
    with record_sql(record) as sql:
        members = branch_members(sql, resolved)
    member_keys = set(zip(members["component"], members["name"], strict=True))

    for metric, column in {
        "installed_capacity": "nominal_capacity",
        "optimal_capacity": "optimal_capacity",
        "expanded_capacity": "expanded_capacity",
    }.items():
        frame = _engine(
            record,
            metric,
            bus_carrier=resolved,
            components=BRANCHES,
            at_port=0,
            groupby=["name", "carrier"],
        ).set_index(["component", "name"])["value"]
        values = branches[column]
        assert values is not None
        for key, value in zip(keys, values, strict=True):
            assert value == pytest.approx(float(frame[key]), rel=1e-9, abs=1e-6)
        nonzero = {k for k, v in frame.items() if abs(v) > 1e-6} & member_keys
        assert nonzero <= set(keys), (metric, nonzero - set(keys))


@pytest.mark.parametrize(
    ("step", "windowed"),
    [("all", False), ("M", False), ("snapshot", False), ("D", True), ("W", True)],
)
def test_map_frames_equal_the_engine(
    record: Path, step: str, *, windowed: bool
) -> None:
    start = end = None
    window: dict[str, Any] = {}
    if windowed:
        with record_sql(record) as sql:
            snapshots = sql.query(f"SELECT snapshot FROM {sql.snapshot_weightings}")
        stamps = sorted(pd.to_datetime(snapshots["snapshot"]))
        start, end = (
            stamps[len(stamps) // 4].to_pydatetime(),
            stamps[min(len(stamps) - 1, len(stamps) // 4 + 24 * 10)].to_pydatetime(),
        )
        window = {"window": {"start": start, "end": end}}
    body = network_map_frames(record, None, step=step, start=start, end=end)  # type: ignore[arg-type]
    resolved = body["carrier"]
    assert body["has_results"]
    engine_step = None if step == "all" else step
    carriers = body["transmission_carriers"]

    energy = _engine(
        record,
        "energy_balance",
        bus_carrier=resolved,
        groupby=["bus", "carrier"],
        step=engine_step,
        **window,
    )
    energy = energy[~energy["carrier"].isin(carriers)]
    by_step = "step" in energy.columns
    keys = ["bus", "carrier", *(["step"] if by_step else [])]
    summed = energy.groupby(keys)["value"].sum()
    buses = body["buses"]
    assert buses["bus"]
    # The engine labels a bucket by its first snapshot, the frame by its start:
    # compare in step order.
    engine_steps = sorted({k[2] for k in summed.index}) if by_step else [None]
    assert len(engine_steps) == len(body["steps"]["start"])
    for k, engine_key in enumerate(engine_steps):
        for j, (bus, carrier) in enumerate(
            zip(buses["bus"], buses["carrier"], strict=True)
        ):
            key = (bus, carrier, engine_key) if by_step else (bus, carrier)
            assert buses["energy"][k][j] == pytest.approx(
                float(summed.get(key, 0.0)), rel=1e-9, abs=1e-6
            )

    nonzero_energy = {k for k, v in summed.items() if abs(v) > 1e-6}
    listed = {
        (bus, carrier, engine_key) if by_step else (bus, carrier)
        for bus, carrier in zip(buses["bus"], buses["carrier"], strict=True)
        for engine_key in engine_steps
    }
    assert {k[:2] for k in nonzero_energy} <= {k[:2] for k in listed}

    flow = _engine(
        record,
        "transmission",
        bus_carrier=resolved,
        groupby=["name", "carrier"],
        groupby_time="mean",
        step=engine_step,
        **window,
    ).set_index(["component", "name", *(["step"] if by_step else [])])["value"]
    branches = body["branches"]
    assert branches["name"]
    for k, engine_key in enumerate(engine_steps):
        for i, (component, name) in enumerate(
            zip(branches["component"], branches["name"], strict=True)
        ):
            key = (component, name, engine_key) if by_step else (component, name)
            assert branches["flow"][k][i] == pytest.approx(
                float(flow.get(key, 0.0)), rel=1e-9, abs=1e-6
            )
    with record_sql(record) as sql:
        members = branch_members(sql, resolved)
    member_keys = set(zip(members["component"], members["name"], strict=True))
    nonzero_flow = {k[:2] for k, v in flow.items() if abs(v) > 1e-6} & member_keys
    assert nonzero_flow <= set(
        zip(branches["component"], branches["name"], strict=True)
    )


def test_the_energy_balance_plot_total_equals_the_engine(record: Path) -> None:
    result = render_plot(record, "energy_balance", {"per": "total"})
    resolved = network_map_frames(record, None, step="all", start=None, end=None)
    carriers = resolved["transmission_carriers"]
    engine = _engine(
        record, "energy_balance", bus_carrier=resolved["carrier"], groupby=["carrier"]
    )
    engine = engine[~engine["carrier"].isin(carriers)]
    expected = engine.groupby("carrier")["value"].sum()

    actual = dict(result["frame"]["rows"])
    assert actual
    for carrier, value in actual.items():
        assert value == pytest.approx(float(expected[carrier]), rel=1e-9, abs=1e-6)
    nonzero = {c for c, v in expected.items() if abs(v) > 1e-6}
    assert nonzero <= set(actual)


@pytest.mark.parametrize(
    ("kind", "metric"),
    [
        ("installed_capacity", "installed_capacity"),
        ("optimal_capacity", "optimal_capacity"),
        ("expanded_capacity", "expanded_capacity"),
        ("capex", "capex"),
    ],
)
def test_the_capacity_plots_equal_the_engine(
    record: Path, kind: str, metric: str
) -> None:
    result = render_plot(record, kind, {})
    carrier = network_map_metrics(record, None)
    dropped = carrier["transmission_carriers"]
    resolved = carrier["carrier"]
    bus_side = _engine(record, metric, bus_carrier=resolved, groupby=["carrier"])
    expected = (
        bus_side[~bus_side["carrier"].isin(dropped)].groupby("carrier")["value"].sum()
    )
    if dropped:
        branch = _engine(
            record,
            metric,
            bus_carrier=resolved,
            carrier=dropped,
            components=BRANCHES,
            at_port=0,
            groupby=["carrier"],
        )
        expected = expected.add(
            branch.groupby("carrier")["value"].sum(), fill_value=0.0
        )

    actual = dict(result["frame"]["rows"])
    assert actual
    for key, value in actual.items():
        assert value == pytest.approx(float(expected[key]), rel=1e-9, abs=1e-6)
    assert {k for k, v in expected.items() if abs(v) > 1e-6} <= set(actual)
