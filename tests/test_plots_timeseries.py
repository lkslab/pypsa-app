"""Parity for the three time-series kinds against `n.statistics.*`/`n.buses_t`,
HTTP through the render route, in the style of `tests/test_plots_capacity.py`
and `tests/test_map_frames.py`.

`dispatch_network()` (`tests/helpers/networks.py`) is the shared fixture
network: it prices through `wind1.marginal_cost` so marginal prices are
well-defined, and its loads vary over 6 hourly snapshots so a daily step
actually buckets more than one snapshot together.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pypsa.statistics.expressions import get_transmission_carriers

from pypsa_app.backend.api.routes.plots import router as plots_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from pypsa_app.backend.services.plots.base import automatic_step
from pypsa_app.backend.services.statistics.time import MapHorizon
from tests.helpers.networks import (
    dispatch_network,
    example_network,
    solved,
    two_period_network,
    with_weightings,
    write_record_network,
)

if TYPE_CHECKING:
    import uuid

    import httpx
    import pypsa
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((plots_router, "/plots"))


@dataclass(frozen=True)
class PlotsClient:
    client: TestClient
    network_id: uuid.UUID

    def get(self, kind: str, **params: Any) -> httpx.Response:
        return self.client.post(
            "/plots/render",
            json={
                "kind": kind,
                "network_id": str(self.network_id),
                "params": params,
            },
        )

    def render(self, kind: str, **params: Any) -> dict[str, Any]:
        res = self.get(kind, **params)
        assert res.status_code == 200, res.text
        return res.json()


@dataclass(frozen=True)
class Dispatched:
    solved: PlotsClient
    unsolved: PlotsClient
    network: pypsa.Network  # the solved copy, for parity calls


@pytest.fixture
def dispatched(app: FastAPI, tmp_path: Path) -> Dispatched:
    base = dispatch_network()
    unsolved_id = write_record_network(base.copy(), tmp_path)
    solved_network = solved(base.copy())
    solved_id = write_record_network(solved_network, tmp_path)
    client = TestClient(app)
    return Dispatched(
        solved=PlotsClient(client, solved_id),
        unsolved=PlotsClient(client, unsolved_id),
        network=solved_network,
    )


def _transmission_carriers(n: pypsa.Network, bus_carrier: str) -> list[str]:
    index = get_transmission_carriers(n, bus_carrier)
    return sorted({c for _, c in index})


# --- energy_balance -----------------------------------------------------


def _energy_total_reference(n: pypsa.Network, bus_carrier: str) -> dict[str, float]:
    """Bus-side carrier totals over the whole horizon, transmission excluded."""
    transmission = _transmission_carriers(n, bus_carrier)
    non_transmission = [c for c in n.carriers.index if c not in transmission]
    result = n.statistics.energy_balance(
        groupby=["carrier"],
        bus_carrier=bus_carrier,
        carrier=non_transmission,
        nice_names=False,
        drop_zero=False,
        round=12,
    )
    if result.empty:
        return {}
    summed = result.groupby(level="carrier").sum()
    return {k: float(v) for k, v in summed.items() if abs(v) > 1e-9}


def _energy_step_reference(n: pypsa.Network, bus_carrier: str) -> pd.DataFrame:
    """`carrier x snapshot` MW, transmission excluded, matching `contributions`."""
    transmission = _transmission_carriers(n, bus_carrier)
    non_transmission = [c for c in n.carriers.index if c not in transmission]
    result = n.statistics.energy_balance(
        groupby=["carrier"],
        bus_carrier=bus_carrier,
        carrier=non_transmission,
        groupby_time=False,
        nice_names=False,
        drop_zero=False,
        round=12,
    )
    return result.groupby(level="carrier").sum()


def _long_to_wide(rows: list[list[Any]], *, group_col: str) -> pd.DataFrame:
    """`[[step, group, value], ...]` as a `group x step` frame."""
    frame = pd.DataFrame(rows, columns=["step", group_col, "value"])
    return frame.pivot_table(
        index=group_col, columns="step", values="value", aggfunc="sum"
    )


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_energy_balance_total_matches_pypsa_statistics(
    dispatched: Dispatched, carrier: str
) -> None:
    body = dispatched.solved.render("energy_balance", bus_carrier=carrier, per="total")
    assert body["frame"]["columns"] == ["group", "value"]

    actual = dict(body["frame"]["rows"])
    expected = _energy_total_reference(dispatched.network, carrier)
    for key in set(actual) | set(expected):
        assert actual.get(key, 0.0) == pytest.approx(
            expected.get(key, 0.0), abs=1e-6
        ), key


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_energy_balance_step_matches_pypsa_statistics(
    dispatched: Dispatched, carrier: str
) -> None:
    body = dispatched.solved.render(
        "energy_balance", bus_carrier=carrier, per="step", step="snapshot"
    )
    assert body["frame"]["columns"] == ["step", "carrier", "value"]

    actual = _long_to_wide(body["frame"]["rows"], group_col="carrier")
    reference = _energy_step_reference(dispatched.network, carrier)
    reference.columns = [ts.isoformat() for ts in reference.columns]

    for key in reference.index:
        if key in actual.index:
            row = actual.loc[key]
        else:
            row = pd.Series(0.0, index=reference.columns)
        for step in reference.columns:
            assert row.get(step, 0.0) == pytest.approx(
                float(reference.loc[key, step]), abs=1e-6
            )


def test_energy_balance_incompatible_chart_and_per_is_422(
    dispatched: Dispatched,
) -> None:
    res = dispatched.solved.get("energy_balance", per="total", chart="area")
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "Invalid parameters for plot 'energy_balance': chart"


def test_energy_balance_option_has_no_title(dispatched: Dispatched) -> None:
    body = dispatched.solved.render("energy_balance", bus_carrier="AC", per="step")
    assert "title" not in body["option"]
    body_total = dispatched.solved.render(
        "energy_balance", bus_carrier="AC", per="total"
    )
    assert "title" not in body_total["option"]


def test_energy_balance_automatic_step_gives_per_snapshot_buckets(
    dispatched: Dispatched,
) -> None:
    """No `step` (the client's `Automatic` option) on the 6-hour fixture must
    still bucket per snapshot, not collapse to the map lens' `"all"` default.
    """
    body = dispatched.solved.render("energy_balance", bus_carrier="AC", per="step")
    steps = {row[0] for row in body["frame"]["rows"]}
    assert len(steps) == 6


def test_energy_balance_frame_defaults_unit_matches_the_option_axis(
    app: FastAPI, tmp_path: Path
) -> None:
    """A non-MWh bus carrier: the response's heading and its own chart axis
    must agree on the unit, not the generic "MWh" `frame_defaults` falls back
    to when it cannot see the record.
    """
    n = dispatch_network()
    n.buses.loc[["a0", "a1", "a2"], "unit"] = "MW_th"
    network_id = write_record_network(solved(n), tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    body = plots.render("energy_balance", bus_carrier="AC", per="step")

    assert body["frame_defaults"]["unit"] == "MW_th"
    assert body["option"]["yAxis"]["name"] == "MW_th"


# --- transmission ---------------------------------------------------------


def _transmission_capacity_reference(
    n: pypsa.Network, bus_carrier: str
) -> dict[str, float]:
    transmission = _transmission_carriers(n, bus_carrier)
    if not transmission:
        return {}
    branch_side = n.statistics.installed_capacity(
        components=["Line", "Link", "Transformer"],
        groupby=["carrier"],
        at_port="bus0",
        bus_carrier=bus_carrier,
        carrier=transmission,
        nice_names=False,
        drop_zero=False,
        round=12,
    )
    if branch_side.empty:
        return {}
    summed = branch_side.groupby(level="carrier").sum()
    return {k: float(v) for k, v in summed.items() if abs(v) > 1e-9}


def _member_carrier(n: pypsa.Network, component: str, name: str) -> str:
    static = n.components[component].static
    if "carrier" not in static.columns:
        return ""
    value = static.loc[name, "carrier"]
    return value if isinstance(value, str) and value else ""


def _transmission_flow_reference(n: pypsa.Network, bus_carrier: str) -> pd.DataFrame:
    """`carrier x snapshot` MW, transmission members summed by their own carrier."""
    per_member = n.statistics.transmission(
        groupby=False,
        bus_carrier=bus_carrier,
        groupby_time=False,
        nice_names=False,
        drop_zero=False,
        round=12,
    )
    if per_member.empty:
        return per_member
    carriers = [
        _member_carrier(n, component, name) for component, name in per_member.index
    ]
    return per_member.groupby(carriers).sum()


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_transmission_capacity_matches_pypsa_statistics(
    dispatched: Dispatched, carrier: str
) -> None:
    body = dispatched.solved.render(
        "transmission", bus_carrier=carrier, value="capacity"
    )
    assert body["frame"]["columns"] == ["group", "value"]

    actual = dict(body["frame"]["rows"])
    expected = _transmission_capacity_reference(dispatched.network, carrier)
    for key in set(actual) | set(expected):
        assert actual.get(key, 0.0) == pytest.approx(
            expected.get(key, 0.0), abs=1e-6
        ), key


def test_transmission_capacity_on_unsolved_record_succeeds(
    dispatched: Dispatched,
) -> None:
    body = dispatched.unsolved.render(
        "transmission", bus_carrier="AC", value="capacity"
    )
    assert body["frame"]["columns"] == ["group", "value"]
    assert body["frame"]["rows"]


def test_transmission_flow_matches_pypsa_statistics(dispatched: Dispatched) -> None:
    body = dispatched.solved.render(
        "transmission", bus_carrier="AC", value="flow", step="snapshot"
    )
    assert body["frame"]["columns"] == ["step", "carrier", "value"]

    actual = _long_to_wide(body["frame"]["rows"], group_col="carrier")
    reference = _transmission_flow_reference(dispatched.network, "AC")
    reference.columns = [ts.isoformat() for ts in reference.columns]

    for key in reference.index:
        if key in actual.index:
            row = actual.loc[key]
        else:
            row = pd.Series(0.0, index=reference.columns)
        for step in reference.columns:
            assert row.get(step, 0.0) == pytest.approx(
                float(reference.loc[key, step]), abs=1e-6
            )


def test_transmission_flow_automatic_step_gives_per_snapshot_buckets(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.render("transmission", bus_carrier="AC", value="flow")
    steps = {row[0] for row in body["frame"]["rows"]}
    assert len(steps) == 6


def test_transmission_flow_on_unsolved_record_is_422(dispatched: Dispatched) -> None:
    res = dispatched.unsolved.get("transmission", value="flow")
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "The network has no optimization results"


def test_transmission_incompatible_chart_and_value_is_422(
    dispatched: Dispatched,
) -> None:
    res = dispatched.solved.get("transmission", value="flow", chart="bar")
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "Invalid parameters for plot 'transmission': chart"


# --- marginal_price ---------------------------------------------------------


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_marginal_price_matches_resampled_buses_t(
    dispatched: Dispatched, carrier: str
) -> None:
    body = dispatched.solved.render(
        "marginal_price", bus_carrier=carrier, step="snapshot"
    )
    assert body["frame"]["columns"] == ["step", "value"]

    x_buses = dispatched.network.buses.index[
        dispatched.network.buses["carrier"] == carrier
    ]
    reference = (
        dispatched.network.buses_t.marginal_price[x_buses]
        .mean(axis=1)
        .resample("1h")
        .mean()
    )
    reference.index = [ts.isoformat() for ts in reference.index]

    actual = dict(body["frame"]["rows"])
    for step, value in reference.items():
        assert actual[step] == pytest.approx(float(value), abs=1e-6)


def test_marginal_price_whole_horizon_matches_pypsa_statistics_prices(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.render("marginal_price", bus_carrier="AC", step="snapshot")
    values = [v for _, v in body["frame"]["rows"]]
    actual_mean = sum(values) / len(values)

    reference = dispatched.network.statistics.prices(
        bus_carrier="AC", groupby_time=False, drop_zero=False
    )
    expected_mean = float(reference.to_numpy().mean())
    assert actual_mean == pytest.approx(expected_mean, abs=1e-6)


def test_a_daily_step_buckets_marginal_price_correctly(
    app: FastAPI, tmp_path: Path
) -> None:
    """Shift the fixture to start at 22:00 so 6 hourly snapshots span two days."""
    shifted = dispatch_network(
        snapshots=pd.date_range("2024-01-01 22:00", periods=6, freq="h")
    )
    solved_network = solved(shifted)
    network_id = write_record_network(solved_network, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    hourly = plots.render("marginal_price", bus_carrier="AC", step="snapshot")
    daily = plots.render("marginal_price", bus_carrier="AC", step="D")

    hour_values = [v for _, v in hourly["frame"]["rows"]]
    day_values = [v for _, v in daily["frame"]["rows"]]
    assert len(day_values) == 2
    assert day_values[0] == pytest.approx(sum(hour_values[:2]) / 2, abs=1e-6)
    assert day_values[1] == pytest.approx(sum(hour_values[2:]) / 4, abs=1e-6)


def test_marginal_price_option_has_no_title(dispatched: Dispatched) -> None:
    body = dispatched.solved.render("marginal_price", bus_carrier="AC")
    assert "title" not in body["option"]
    assert body["option"]["series"][0]["name"] == "AC"


def test_a_timestamp_axis_encodes_each_datum_as_a_step_value_pair(
    dispatched: Dispatched,
) -> None:
    """ECharts ignores `xAxis.data` on a time axis and reads a bare scalar
    datum as both x and y, so every series datum is its own `[step, value]`
    pair there and the axis carries no `data`."""
    body = dispatched.solved.render("marginal_price", bus_carrier="AC")
    option = body["option"]
    assert option["xAxis"] == {"type": "time"}
    steps = [row[0] for row in body["frame"]["rows"]]
    values = [row[1] for row in body["frame"]["rows"]]
    assert option["series"][0]["data"] == [
        list(pair) for pair in zip(steps, values, strict=True)
    ]
    assert steps[0].startswith("2")


def test_marginal_price_automatic_step_gives_per_snapshot_buckets(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.render("marginal_price", bus_carrier="AC")
    assert len(body["frame"]["rows"]) == 6


def _inject_marginal_price_coverage_gap(
    record_path: Path, network: pypsa.Network
) -> None:
    """Rewrite `outputs/marginal_price.parquet` with uneven per-snapshot coverage.

    `a0`=10, `a2`=90 at every snapshot, `a1`=20 at every snapshot except the
    first, where its row is dropped entirely - the record's own encoding of
    an unassigned dual (see `statistics.frames`'s module docstring and
    `statistics.sources.covered_grouped`). Asymmetric prices so dropping `a1`
    actually shifts the per-snapshot mean, not just its row count.
    """
    path = record_path / "outputs" / "marginal_price.parquet"
    con = duckdb.connect()
    frame = con.execute(f"SELECT * FROM read_parquet('{path}')").fetchdf()
    template = frame.iloc[0]
    prices = {"a0": 10.0, "a1": 20.0, "a2": 90.0}
    rows = []
    for bus, price in prices.items():
        for position, snapshot in enumerate(network.snapshots):
            if bus == "a1" and position == 0:
                continue
            row = template.copy()
            row["entity"] = bus
            row["timestep"] = snapshot
            row["value"] = price
            rows.append(row)
    kept = frame[~frame["entity"].isin(prices)]
    replaced = pd.concat([kept, pd.DataFrame(rows)], ignore_index=True)
    con.register("_tmp", replaced)
    con.execute(f"COPY _tmp TO '{path}' (FORMAT PARQUET)")
    con.unregister("_tmp")


def test_marginal_price_averages_per_snapshot_before_bucketing(
    app: FastAPI, tmp_path: Path
) -> None:
    """A flat `AVG` over every `(bus, snapshot)` row over-weights the five
    snapshots where all three AC buses have a row against the one snapshot
    where `a1` is missing (an unassigned dual): `n.buses_t.marginal_price`'s
    own `.mean(axis=1)` skips a missing bus per snapshot before ever
    averaging across time, so the per-step aggregation must too, or the two
    diverge - the rectangular fixture used everywhere else never exercises
    this gap since every bus has a row at every snapshot there.
    """
    network = solved(dispatch_network())
    network_id = write_record_network(network, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _inject_marginal_price_coverage_gap(record_path, network)

    plots = PlotsClient(TestClient(app), network_id)
    body = plots.render("marginal_price", bus_carrier="AC", step="D")

    assert len(body["frame"]["rows"]) == 1
    actual = body["frame"]["rows"][0][1]

    per_snapshot_means = [50.0, 40.0, 40.0, 40.0, 40.0, 40.0]
    correct = sum(per_snapshot_means) / len(per_snapshot_means)
    flat_avg = (10.0 + 90.0 + 5 * (10.0 + 20.0 + 90.0)) / (2 + 5 * 3)
    assert correct != pytest.approx(flat_avg, abs=1e-3)  # sanity: they diverge
    assert actual == pytest.approx(correct, abs=1e-6)


# --- a non-timestamp snapshot axis --------------------------------------


def test_a_non_timestamp_axis_renders_position_labels(
    app: FastAPI, tmp_path: Path
) -> None:
    solved_network = solved(dispatch_network(snapshots=pd.RangeIndex(6)))
    network_id = write_record_network(solved_network, tmp_path)

    plots = PlotsClient(TestClient(app), network_id)

    energy = plots.render("energy_balance", bus_carrier="AC", per="step")
    steps = sorted({row[0] for row in energy["frame"]["rows"]}, key=int)
    assert steps == [str(i) for i in range(6)]

    price = plots.render("marginal_price", bus_carrier="AC")
    assert [row[0] for row in price["frame"]["rows"]] == [str(i) for i in range(6)]
    # A category axis keeps its labels as `data`, its series a bare value list.
    assert price["option"]["xAxis"] == {
        "type": "category",
        "data": [str(i) for i in range(6)],
    }
    assert all(not isinstance(v, list) for v in price["option"]["series"][0]["data"])


# --- automatic_step (pure unit) --------------------------------------------


def _horizon(hours: float) -> MapHorizon:
    start = pd.Timestamp("2024-01-01")
    end = start + pd.Timedelta(hours=hours)
    return MapHorizon(start=start.isoformat(), end=end.isoformat(), count=1)


def test_automatic_step_is_snapshot_off_a_non_timestamp_axis() -> None:
    """A non-timestamp axis never buckets coarser than one row per snapshot -
    coerced to `"snapshot"` even for a horizon that would resolve to `"W"` on
    a timestamp axis, and for a missing horizon too.
    """
    assert automatic_step(_horizon(24.0 * 365), is_datetime=False) == "snapshot"
    assert automatic_step(None, is_datetime=False) == "snapshot"


def test_automatic_step_thresholds_on_a_timestamp_axis() -> None:
    """`"snapshot"` up to 72h, `"D"` up to 90 days, `"W"` beyond - both
    boundaries inclusive on the finer side.
    """
    assert automatic_step(_horizon(72.0), is_datetime=True) == "snapshot"
    assert automatic_step(_horizon(72.0001), is_datetime=True) == "D"
    assert automatic_step(_horizon(24.0 * 90.0), is_datetime=True) == "D"
    assert automatic_step(_horizon(24.0 * 90.0 + 0.001), is_datetime=True) == "W"


def test_automatic_step_is_snapshot_for_a_missing_horizon() -> None:
    """A `None` horizon (no results) reads as a zero-hour span, resolving to
    `"snapshot"` rather than raising.
    """
    assert automatic_step(None, is_datetime=True) == "snapshot"


# --- real snapshot weightings ----------------------------------------------


@pytest.fixture
def weighted(app: FastAPI, tmp_path: Path) -> Dispatched:
    """The dispatch network solved under objective/generators/stores that differ."""
    network = solved(with_weightings(dispatch_network()))
    client = PlotsClient(TestClient(app), write_record_network(network, tmp_path))
    return Dispatched(solved=client, unsolved=client, network=network)


def _weighted_energy_total_reference(
    n: pypsa.Network, bus_carrier: str
) -> dict[str, float]:
    """Carrier totals, each member's power times its type's weighting column.

    `n.statistics.energy_balance` weighs every component by `generators`, but
    the record's contract is `stores` for `Store`/`StorageUnit`, so the
    reference weighs the unweighted per-snapshot power itself.
    """
    transmission = _transmission_carriers(n, bus_carrier)
    non_transmission = [c for c in n.carriers.index if c not in transmission]
    power = n.statistics.energy_balance(
        groupby=["carrier"],
        bus_carrier=bus_carrier,
        carrier=non_transmission,
        groupby_time=False,
        nice_names=False,
        drop_zero=False,
        round=12,
    )
    totals: dict[str, float] = {}
    for (component, carrier), series in power.iterrows():
        column = "stores" if component in {"Store", "StorageUnit"} else "generators"
        weights = n.snapshot_weightings[column].to_numpy()
        totals[carrier] = totals.get(carrier, 0.0) + float(series.to_numpy() @ weights)
    return {k: v for k, v in totals.items() if abs(v) > 1e-9}


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_weighted_energy_balance_total_weighs_each_type_by_its_column(
    weighted: Dispatched, carrier: str
) -> None:
    body = weighted.solved.render("energy_balance", bus_carrier=carrier, per="total")

    actual = dict(body["frame"]["rows"])
    expected = _weighted_energy_total_reference(weighted.network, carrier)
    assert expected
    for key in set(actual) | set(expected):
        assert actual.get(key, 0.0) == pytest.approx(
            expected.get(key, 0.0), abs=1e-6
        ), key


def test_weighted_transmission_flow_is_the_generators_weighted_mean(
    weighted: Dispatched,
) -> None:
    body = weighted.solved.render(
        "transmission", bus_carrier="AC", value="flow", step="D"
    )
    reference = _transmission_flow_reference(weighted.network, "AC")
    generators = weighted.network.snapshot_weightings["generators"].to_numpy()

    actual = dict(zip(*[[row[i] for row in body["frame"]["rows"]] for i in (1, 2)]))
    for carrier in reference.index:
        expected = (reference.loc[carrier].to_numpy() * generators).sum()
        assert actual.get(carrier, 0.0) == pytest.approx(
            float(expected / generators.sum()), abs=1e-6
        )


def test_weighted_marginal_price_is_the_generators_weighted_mean(
    weighted: Dispatched,
) -> None:
    n = weighted.network
    body = weighted.solved.render("marginal_price", bus_carrier="AC", step="D")
    x_buses = n.buses.index[n.buses["carrier"] == "AC"]
    per_snapshot = n.buses_t.marginal_price[x_buses].mean(axis=1)
    generators = n.snapshot_weightings["generators"]
    expected = (per_snapshot * generators).sum() / generators.sum()

    ((_, value),) = body["frame"]["rows"]
    assert value == pytest.approx(float(expected), abs=1e-6)
    assert value != pytest.approx(float(per_snapshot.mean()), abs=1e-6)


# --- multi-period and stochastic records are refused -----------------------


@pytest.mark.parametrize("shape", ["multi-period", "stochastic"])
@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("installed_capacity", {}),
        ("energy_balance", {"per": "total"}),
        ("transmission", {"value": "capacity"}),
        ("marginal_price", {}),
        ("attribute", {"component": "Bus", "source": "v_nom"}),
    ],
)
def test_render_plot_refuses_a_record_with_a_second_axis(
    app: FastAPI, tmp_path: Path, shape: str, kind: str, params: dict[str, str]
) -> None:
    network = (
        two_period_network()
        if shape == "multi-period"
        else example_network("stochastic_network")
    )
    plots = PlotsClient(TestClient(app), write_record_network(network, tmp_path))

    res = plots.get(kind, **params)

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == (
        f"statistics for {shape} networks are not available yet; "
        "they arrive with the statistics engine"
    )
