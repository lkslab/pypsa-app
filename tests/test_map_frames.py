"""The map frames endpoint, time-varying energy balance and flow per step.

Asserted through HTTP, in the style of `tests/test_map_metrics.py`. A
hand-built network is written as a record directly, and the in-memory
`pypsa.Network` is kept alongside it so parity assertions can call
`n.statistics.*` on the exact same data the record holds.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient
from pypsa.statistics.expressions import (
    get_transmission_branches,
    get_transmission_carriers,
)

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from pypsa_app.backend.services import record as record_module
from tests.helpers.networks import dispatch_network, solved, write_record_network

if TYPE_CHECKING:
    import uuid

    import httpx
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


@dataclass(frozen=True)
class FramesClient:
    client: TestClient
    network_id: uuid.UUID

    def get(self, **params: Any) -> httpx.Response:
        path = f"/networks/{self.network_id}/map/frames"
        return self.client.get(path, params=params)

    def fetch(self, **params: Any) -> dict[str, Any]:
        res = self.get(**params)
        assert res.status_code == 200, res.text
        return res.json()


@dataclass(frozen=True)
class Dispatched:
    solved: FramesClient
    unsolved: FramesClient
    network: pypsa.Network  # the solved copy, for parity calls


@pytest.fixture
def dispatched(app: FastAPI, tmp_path: Path) -> Dispatched:
    base = dispatch_network()
    unsolved_id = write_record_network(base.copy(), tmp_path)
    solved_network = solved(base.copy())
    solved_id = write_record_network(solved_network, tmp_path)
    client = TestClient(app)
    return Dispatched(
        solved=FramesClient(client, solved_id),
        unsolved=FramesClient(client, unsolved_id),
        network=solved_network,
    )


def _energy_reference(n: pypsa.Network, bus_carrier: str) -> pd.DataFrame:
    """`(bus, carrier) x snapshot` MW, the parity contract's own numbers."""
    transmission_index = get_transmission_carriers(n, bus_carrier)
    transmission = {c for _, c in transmission_index}
    non_transmission = [c for c in n.carriers.index if c not in transmission]
    return (
        n.statistics.energy_balance(
            bus_carrier=bus_carrier,
            groupby=["bus", "carrier"],
            carrier=non_transmission,
            groupby_time=False,
            nice_names=False,
            drop_zero=False,
            # `round=None` inherits the module's coarse default (see
            # `test_map_metrics._results_reference`), so ask for full precision here.
            round=12,
        )
        .groupby(level=["bus", "carrier"])
        .sum()
    )


def _flow_reference(n: pypsa.Network, bus_carrier: str) -> pd.DataFrame:
    """`(component, name) x snapshot` MW, the transmission parity numbers."""
    return n.statistics.transmission(
        groupby=False,
        bus_carrier=bus_carrier,
        groupby_time=False,
        nice_names=False,
        drop_zero=False,
        round=12,
    )


def _energy_matrix(body: dict[str, Any]) -> pd.DataFrame:
    """`body["buses"]` as a `(bus, carrier) x step` frame, step-labelled."""
    index = pd.MultiIndex.from_tuples(
        list(zip(body["buses"]["bus"], body["buses"]["carrier"], strict=True)),
        names=["bus", "carrier"],
    )
    energy = body["buses"]["energy"]  # energy[k][j]
    data = list(zip(*energy, strict=True)) if energy else []
    return pd.DataFrame(data, index=index, columns=body["steps"]["start"])


def _flow_matrix(body: dict[str, Any]) -> pd.DataFrame:
    index = pd.MultiIndex.from_tuples(
        list(zip(body["branches"]["component"], body["branches"]["name"], strict=True)),
        names=["component", "name"],
    )
    flow = body["branches"]["flow"]  # flow[k][i]
    data = list(zip(*flow, strict=True)) if flow else []
    return pd.DataFrame(data, index=index, columns=body["steps"]["start"])


# --- basic carrier resolution and shape ------------------------------------


def test_the_default_carrier_is_ac(dispatched: Dispatched) -> None:
    body = dispatched.solved.fetch()
    assert body["carrier"] == "AC"


def test_an_unknown_carrier_is_a_404(dispatched: Dispatched) -> None:
    res = dispatched.solved.get(carrier="Nonesuch")
    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Carrier 'Nonesuch' has no buses"


def test_a_missing_record_reads_as_gone(dispatched: Dispatched) -> None:
    with new_session() as db:
        row = db.get(Network, dispatched.solved.network_id)
        shutil.rmtree(row.record_path)

    res = dispatched.solved.get()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_reading_frames_never_builds_the_network(
    dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The frames route reads the record through the SQL door, never through a
    full `pypsa.Network` build.

    Patches the deepest build seam, `PyPSA.build` itself, rather than
    `record_module.build_network`: `networks.load.load_network` imports
    `build_network` by name, so a patch on the module attribute never reaches
    that already-bound reference. `PyPSA` is a shared singleton, so patching
    its `build` method catches every path that ends up calling it.
    """

    def _boom(record: object) -> pypsa.Network:
        msg = f"PyPSA.build should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(record_module.PyPSA, "build", _boom)

    dispatched.solved.fetch()


def test_an_unsolved_record_reports_no_results_with_a_filled_horizon(
    dispatched: Dispatched,
) -> None:
    body = dispatched.unsolved.fetch()

    assert body["has_results"] is False
    assert body["steps"] == {"start": [], "weight": []}
    assert body["buses"] == {"bus": [], "carrier": [], "energy": []}
    assert body["branches"] == {"name": [], "component": [], "carrier": [], "flow": []}
    assert body["horizon"] is not None
    assert body["horizon"]["count"] == 6
    assert body["step"] == "all"
    assert body["datetime"] is True


# --- energy parity -----------------------------------------------------


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_snapshot_step_energy_matches_the_energy_balance_reference(
    dispatched: Dispatched, carrier: str
) -> None:
    body = dispatched.solved.fetch(carrier=carrier, step="snapshot")
    reference = _energy_reference(dispatched.network, carrier)
    reference.columns = [ts.isoformat() for ts in reference.columns]

    actual = _energy_matrix(body)
    for key in reference.index:
        if key in actual.index:
            row = actual.loc[key]
        else:
            row = pd.Series(0.0, index=reference.columns)
        for step in reference.columns:
            assert row[step] == pytest.approx(float(reference.loc[key, step]), abs=1e-6)


def test_transmission_carriers_are_absent_from_the_bus_side(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch(carrier="AC", step="snapshot")
    assert not (set(body["buses"]["carrier"]) & set(body["transmission_carriers"]))


def test_loads_are_negative(dispatched: Dispatched) -> None:
    body = dispatched.solved.fetch(carrier="AC", step="snapshot")
    actual = _energy_matrix(body)
    # `load1` and `load_a2` both carry "electricity demand" at a1/a2.
    assert (actual.loc[("a1", "electricity demand")] < 0).all()
    assert (actual.loc[("a2", "electricity demand")] < 0).all()


def test_the_conversion_link_is_negative_at_a0_and_positive_at_h0(
    dispatched: Dispatched,
) -> None:
    ac = _energy_matrix(dispatched.solved.fetch(carrier="AC", step="snapshot"))
    h2 = _energy_matrix(dispatched.solved.fetch(carrier="H2", step="snapshot"))

    assert (ac.loc[("a0", "electrolysis")] <= 0).all()
    assert (h2.loc[("h0", "electrolysis")] >= 0).all()


# --- flow parity ---------------------------------------------------------


def test_snapshot_step_flow_matches_the_transmission_reference(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch(carrier="AC", step="snapshot")
    reference = _flow_reference(dispatched.network, "AC")
    reference.columns = [ts.isoformat() for ts in reference.columns]

    actual = _flow_matrix(body)
    assert set(actual.index) == set(reference.index)
    for key in reference.index:
        for step in reference.columns:
            assert actual.loc[key, step] == pytest.approx(
                float(reference.loc[key, step]), abs=1e-6
            )


def test_the_branch_set_equals_get_transmission_branches(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch(carrier="AC", step="snapshot")
    expected = set(get_transmission_branches(dispatched.network, "AC"))
    actual = set(
        zip(body["branches"]["component"], body["branches"]["name"], strict=True)
    )
    assert actual == expected


# --- steps and weights -----------------------------------------------------


def test_no_step_param_reads_as_all(dispatched: Dispatched) -> None:
    body = dispatched.solved.fetch(carrier="AC")
    assert body["step"] == "all"


def test_step_h_is_a_422(dispatched: Dispatched) -> None:
    res = dispatched.solved.get(carrier="AC", step="h")
    assert res.status_code == 422, res.text


def test_all_step_sums_energy_and_averages_flow_over_the_whole_horizon(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch(carrier="AC", step="all")
    snapshot_body = dispatched.solved.fetch(carrier="AC", step="snapshot")

    assert body["steps"]["start"] == [dispatched.network.snapshots[0].isoformat()]
    assert body["steps"]["weight"] == [6.0]

    all_col = body["steps"]["start"][0]
    energy_all = _energy_matrix(body)
    energy_snap = _energy_matrix(snapshot_body)
    for key in energy_all.index:
        assert energy_all.loc[key, all_col] == pytest.approx(
            energy_snap.loc[key].sum(), abs=1e-6
        )

    flow_all = _flow_matrix(body)
    flow_snap = _flow_matrix(snapshot_body)
    for key in flow_all.index:
        assert flow_all.loc[key, all_col] == pytest.approx(
            flow_snap.loc[key].mean(), abs=1e-6
        )


def test_a_monthly_step_sums_energy_and_averages_flow(
    app: FastAPI, tmp_path: Path
) -> None:
    """Shift the fixture to start at 2024-01-31 22:00 so 6 hourly snapshots
    span two months (22:00-23:00 of Jan 31, then 00:00-03:00 of Feb 1),
    giving weights 2 and 4.
    """
    shifted = dispatch_network(
        snapshots=pd.date_range("2024-01-31 22:00", periods=6, freq="h")
    )
    solved_network = solved(shifted)
    network_id = write_record_network(solved_network, tmp_path)
    client = FramesClient(TestClient(app), network_id)

    body = client.fetch(carrier="AC", step="M")
    assert body["steps"]["start"] == ["2024-01-01T00:00:00", "2024-02-01T00:00:00"]
    assert body["steps"]["weight"] == [2.0, 4.0]

    snapshot_body = client.fetch(carrier="AC", step="snapshot")
    energy_snap = _energy_matrix(snapshot_body)
    energy_month = _energy_matrix(body)
    month_cols = body["steps"]["start"]
    for key in energy_month.index:
        first_two = energy_snap.loc[key].iloc[:2].sum()
        last_four = energy_snap.loc[key].iloc[2:].sum()
        assert energy_month.loc[key, month_cols[0]] == pytest.approx(
            first_two, abs=1e-6
        )
        assert energy_month.loc[key, month_cols[1]] == pytest.approx(
            last_four, abs=1e-6
        )

    flow_snap = _flow_matrix(snapshot_body)
    flow_month = _flow_matrix(body)
    for key in flow_month.index:
        first_two = flow_snap.loc[key].iloc[:2].mean()
        last_four = flow_snap.loc[key].iloc[2:].mean()
        assert flow_month.loc[key, month_cols[0]] == pytest.approx(first_two, abs=1e-6)
        assert flow_month.loc[key, month_cols[1]] == pytest.approx(last_four, abs=1e-6)


def test_a_daily_step_sums_energy_and_averages_flow(
    app: FastAPI, tmp_path: Path
) -> None:
    """Shift the fixture to start at 22:00 so 6 hourly snapshots span two days
    (22:00-23:00 of day one, then 00:00-03:00 of day two), giving weights 2
    and 4.
    """
    shifted = dispatch_network(
        snapshots=pd.date_range("2024-01-01 22:00", periods=6, freq="h")
    )
    solved_network = solved(shifted)
    network_id = write_record_network(solved_network, tmp_path)
    client = FramesClient(TestClient(app), network_id)

    body = client.fetch(carrier="AC", step="D")
    assert body["steps"]["weight"] == [2.0, 4.0]

    snapshot_body = client.fetch(carrier="AC", step="snapshot")
    energy_snap = _energy_matrix(snapshot_body)
    energy_day = _energy_matrix(body)
    day_cols = body["steps"]["start"]
    for key in energy_day.index:
        first_two = energy_snap.loc[key].iloc[:2].sum()
        last_four = energy_snap.loc[key].iloc[2:].sum()
        assert energy_day.loc[key, day_cols[0]] == pytest.approx(first_two, abs=1e-6)
        assert energy_day.loc[key, day_cols[1]] == pytest.approx(last_four, abs=1e-6)

    flow_snap = _flow_matrix(snapshot_body)
    flow_day = _flow_matrix(body)
    for key in flow_day.index:
        first_two = flow_snap.loc[key].iloc[:2].mean()
        last_four = flow_snap.loc[key].iloc[2:].mean()
        assert flow_day.loc[key, day_cols[0]] == pytest.approx(first_two, abs=1e-6)
        assert flow_day.loc[key, day_cols[1]] == pytest.approx(last_four, abs=1e-6)


def test_windowing_returns_only_windowed_steps(dispatched: Dispatched) -> None:
    horizon = dispatched.solved.fetch(carrier="AC", step="snapshot")["horizon"]
    snapshots = list(dispatched.network.snapshots)
    start = snapshots[1].isoformat()
    end = snapshots[4].isoformat()

    windowed = dispatched.solved.fetch(
        carrier="AC", step="snapshot", start=start, end=end
    )

    assert windowed["steps"]["start"] == [ts.isoformat() for ts in snapshots[1:4]]
    assert windowed["horizon"] == horizon

    # The record's naive axis is treated as UTC (the frontend sends `Z`-suffixed
    # ISO timestamps via `Date.toISOString()`). An aware bound at a non-UTC
    # offset must normalise to the same instant, not shift by whatever local
    # time zone the DuckDB session happens to default to.
    aware_start = (snapshots[1] + pd.Timedelta(hours=5)).strftime(
        "%Y-%m-%dT%H:%M:%S"
    ) + "+05:00"
    aware_end = (snapshots[4] + pd.Timedelta(hours=5)).strftime(
        "%Y-%m-%dT%H:%M:%S"
    ) + "+05:00"

    aware_windowed = dispatched.solved.fetch(
        carrier="AC", step="snapshot", start=aware_start, end=aware_end
    )

    assert aware_windowed["steps"]["start"] == windowed["steps"]["start"]
    assert _energy_matrix(aware_windowed).equals(_energy_matrix(windowed))


# --- unit fallback -----------------------------------------------------


def test_the_unit_falls_back_to_mwh_when_buses_carry_no_unit(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch(carrier="AC")
    assert body["units"]["energy_balance"] == "MWh"
    assert body["units"]["flow"] == "MW"


def test_the_unit_is_taken_when_the_buses_share_one(
    app: FastAPI, tmp_path: Path
) -> None:
    n = dispatch_network()
    n.buses.loc[["a0", "a1", "a2"], "unit"] = "MW_th"
    solved_network = solved(n)
    network_id = write_record_network(solved_network, tmp_path)
    client = FramesClient(TestClient(app), network_id)

    body = client.fetch(carrier="AC")
    assert body["units"]["energy_balance"] == "MW_th"


# --- a non-timestamp snapshot axis --------------------------------------


def _rewrite_snapshot_axis_as_positions(record_path: Path) -> None:
    """Replace a record's timestamp snapshot axis with its 0-based positions.

    Rewrites every parquet file under `record_path` carrying a `snapshot`
    column (the dim axis, `inputs/`, `outputs/`) consistently, so the record
    reads as though solved against an integer snapshot axis. A test-only
    rewrite: production code never mutates a record after writing.
    """
    con = duckdb.connect()
    dim_file = record_path / "dims" / "snapshots.parquet"
    mapping = con.execute(
        "SELECT snapshot, row_number() OVER (ORDER BY snapshot) - 1 AS pos "
        f"FROM read_parquet('{dim_file}')"
    ).fetchdf()
    position_of = dict(zip(mapping["snapshot"], mapping["pos"], strict=True))

    def _rewrite(path: Path, *, as_int: bool) -> None:
        frame = con.execute(f"SELECT * FROM read_parquet('{path}')").fetchdf()
        if "snapshot" not in frame.columns:
            return
        frame["snapshot"] = frame["snapshot"].map(position_of)
        if as_int:
            frame["snapshot"] = frame["snapshot"].astype("int64")
        con.register("_tmp", frame)
        con.execute(f"COPY _tmp TO '{path}' (FORMAT PARQUET)")
        con.unregister("_tmp")

    _rewrite(dim_file, as_int=True)
    for sub in ("inputs", "outputs"):
        subdir = record_path / sub
        if subdir.exists():
            for file in subdir.glob("*.parquet"):
                _rewrite(file, as_int=False)


def test_an_integer_snapshot_axis_is_not_datetime_and_positions_as_ranks(
    app: FastAPI, tmp_path: Path
) -> None:
    solved_network = solved(dispatch_network())
    network_id = write_record_network(solved_network, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _rewrite_snapshot_axis_as_positions(record_path)

    client = FramesClient(TestClient(app), network_id)
    body = client.fetch(carrier="AC", step="D")

    assert body["datetime"] is False
    assert body["step"] == "snapshot"
    assert body["horizon"] == {"start": "0", "end": "6", "count": 6}
    assert body["steps"]["start"] == [str(i) for i in range(6)]


def test_an_integer_snapshot_axis_with_step_all_stays_all(
    app: FastAPI, tmp_path: Path
) -> None:
    solved_network = solved(dispatch_network())
    network_id = write_record_network(solved_network, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _rewrite_snapshot_axis_as_positions(record_path)

    client = FramesClient(TestClient(app), network_id)
    body = client.fetch(carrier="AC", step="all")

    assert body["datetime"] is False
    assert body["step"] == "all"
    assert body["steps"]["start"] == ["0"]
    assert body["steps"]["weight"] == [6.0]


# --- a record with no buses -------------------------------------------


def test_a_record_with_no_buses_returns_the_empty_payload(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    network_id = write_record_network(n, tmp_path)
    client = FramesClient(TestClient(app), network_id)

    body = client.fetch()

    assert body["carrier"] is None
    assert body["has_results"] is False
    assert body["buses"]["bus"] == []
    assert body["branches"]["name"] == []
