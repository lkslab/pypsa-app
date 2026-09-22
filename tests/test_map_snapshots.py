"""The map snapshots endpoint, the raw axis plus its timestamp flag.

Asserted through HTTP, in the style of `tests/test_map_frames.py`, whose
`dispatched` fixture, `write_record_network` and integer-axis rewrite helper
this module reuses directly.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from tests.helpers.networks import dispatch_network, solved, write_record_network
from tests.test_map_frames import _rewrite_snapshot_axis_as_positions

if TYPE_CHECKING:
    import uuid

    import httpx
    import pypsa
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


@dataclass(frozen=True)
class SnapshotsClient:
    client: TestClient
    network_id: uuid.UUID

    def get(self, **params: Any) -> httpx.Response:
        path = f"/networks/{self.network_id}/map/snapshots"
        return self.client.get(path, params=params)

    def fetch(self, **params: Any) -> dict[str, Any]:
        res = self.get(**params)
        assert res.status_code == 200, res.text
        return res.json()

    def frames(self, **params: Any) -> dict[str, Any]:
        path = f"/networks/{self.network_id}/map/frames"
        res = self.client.get(path, params=params)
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


def test_an_integer_snapshot_axis_is_not_datetime_and_positions_as_ranks(
    app: FastAPI, tmp_path: Path
) -> None:
    solved_network = solved(dispatch_network())
    network_id = write_record_network(solved_network, tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)
    _rewrite_snapshot_axis_as_positions(record_path)

    client = SnapshotsClient(TestClient(app), network_id)
    body = client.fetch()

    assert body["datetime"] is False
    assert body["snapshots"] == [str(i) for i in range(6)]
    assert body["horizon"] == {"start": "0", "end": "6", "count": 6}


def test_a_missing_record_is_a_404(dispatched: Dispatched) -> None:
    with new_session() as db:
        row = db.get(Network, dispatched.solved.network_id)
        shutil.rmtree(row.record_path)

    res = dispatched.solved.get()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"
