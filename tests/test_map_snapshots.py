"""The map snapshots endpoint, the raw axis plus its timestamp flag.

Asserted through HTTP, in the style of `tests/test_map_frames.py`, sharing its
`write_record_network` and `dispatch_network` helpers via `tests/helpers/networks.py`.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from tests.helpers.networks import (
    RecordedNetwork,
    dispatch_network,
    solved,
    write_record_network,
)

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    import pypsa
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/projects"))


@dataclass(frozen=True)
class SnapshotsClient:
    client: TestClient
    record: RecordedNetwork

    def get(self) -> httpx.Response:
        return self.record.get(self.client, "map/snapshots")

    def fetch(self) -> dict[str, Any]:
        res = self.get()
        assert res.status_code == 200, res.text
        return res.json()

    def frames(self, **params: Any) -> dict[str, Any]:
        res = self.record.get(self.client, "map/frames", **params)
        assert res.status_code == 200, res.text
        return res.json()


@dataclass(frozen=True)
class Dispatched:
    solved: SnapshotsClient
    network: pypsa.Network


@pytest.fixture
def dispatched(app: FastAPI, tmp_path: Path) -> Dispatched:
    base = dispatch_network()
    solved_network = solved(base.copy())
    solved_id = write_record_network(solved_network, tmp_path)
    client = TestClient(app)
    return Dispatched(solved=SnapshotsClient(client, solved_id), network=solved_network)


def test_a_timestamp_axis_reports_datetime_and_every_snapshot(
    dispatched: Dispatched,
) -> None:
    body = dispatched.solved.fetch()

    assert body["datetime"] is True
    assert body["snapshots"] == [ts.isoformat() for ts in dispatched.network.snapshots]


def test_the_horizon_matches_the_frames_endpoint(dispatched: Dispatched) -> None:
    body = dispatched.solved.fetch()
    frames_body = dispatched.solved.frames(carrier="AC")

    assert body["horizon"] == frames_body["horizon"]


def test_an_integer_snapshot_axis_is_not_datetime_and_horizon_spans_its_values(
    app: FastAPI, tmp_path: Path
) -> None:
    solved_network = solved(dispatch_network(snapshots=pd.RangeIndex(10, 16)))
    record = write_record_network(solved_network, tmp_path)

    client = SnapshotsClient(TestClient(app), record)
    body = client.fetch()

    assert body["datetime"] is False
    assert body["snapshots"] == [str(i) for i in range(10, 16)]
    assert body["horizon"] == {"start": "10", "end": "16", "count": 6}


def test_an_integer_snapshot_axis_lists_its_index_values(
    app: FastAPI, tmp_path: Path
) -> None:
    network = solved(dispatch_network(snapshots=pd.RangeIndex(10, 16)))
    client = SnapshotsClient(TestClient(app), write_record_network(network, tmp_path))

    body = client.fetch()

    assert body["datetime"] is False
    assert body["snapshots"] == [str(i) for i in range(10, 16)]


def test_a_missing_record_is_a_404(dispatched: Dispatched) -> None:
    shutil.rmtree(dispatched.solved.record.record_dir)

    res = dispatched.solved.get()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"
