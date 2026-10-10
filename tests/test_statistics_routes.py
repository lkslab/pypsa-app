"""`POST /statistics`: thin HTTP over the engine, shape and equality with it."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.statistics import router as statistics_router
from pypsa_app.backend.models import Network, ProjectRole
from pypsa_app.backend.services.statistics import service as statistics_service
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from tests.helpers.networks import (
    add_network,
    add_recorded_network,
    dispatch_network,
    solved,
)
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((statistics_router, "/statistics"))


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


def _row(db: Session, project, tmp_path: Path, network) -> Network:
    return add_recorded_network(db, project, tmp_path, network)


def _viewer(app: FastAPI, db: Session):
    user = add_user(db)
    project = add_project(db, user)
    authenticate_as(app, user)
    return project


def test_route_equals_the_engine_for_two_networks(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    project = _viewer(app, db)
    first = _row(db, project, tmp_path, solved_network)
    second = _row(db, project, tmp_path, solved_network)
    ids = [str(second.id), str(first.id)]

    res = TestClient(app).post(
        "/statistics",
        json={"metric": "supply", "networks": ids, "groupby_time": "none"},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    query = StatisticsQuery(metric="supply", networks=ids, groupby_time="none")
    expected = compute_statistics(
        query, [Path(second.record_path), Path(first.record_path)]
    )
    # Aligned with the request order, not the database's.
    assert body["metric"] == "supply"
    assert body["unit"] == expected.unit
    assert body["dimensions"] == list(expected.dimensions)
    assert list(body["columns"]) == [*expected.dimensions, "value"]
    assert body["columns"]["network"][0] == ids[0]
    assert set(body["columns"]["network"]) == set(ids)
    assert body["columns"]["value"] == pytest.approx(expected.frame["value"].tolist())
    assert body["columns"]["snapshot"] == [
        pd.Timestamp(v).isoformat() for v in expected.frame["snapshot"]
    ]
    assert len(body["columns"]["value"]) > 0


def test_unknown_grouper_is_422_with_the_known_list(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    project = _viewer(app, db)
    network = _row(db, project, tmp_path, solved_network)

    res = TestClient(app).post(
        "/statistics",
        json={
            "metric": "supply",
            "networks": [str(network.id)],
            "groupby": ["nonsense"],
        },
    )

    assert res.status_code == 422, res.text
    assert "unknown grouper 'nonsense'" in res.json()["detail"]
    assert "known groupers" in res.json()["detail"]


def test_another_users_network_is_404(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    owner_project = add_project(db, add_user(db))
    network = _row(db, owner_project, tmp_path, solved_network)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/statistics",
        json={"metric": "supply", "networks": [str(network.id)]},
    )

    assert res.status_code == 404, res.text


def test_a_list_with_another_users_network_is_404(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    project = _viewer(app, db)
    own = _row(db, project, tmp_path, solved_network)
    other = _row(db, add_project(db, add_user(db)), tmp_path, solved_network)

    res = TestClient(app).post(
        "/statistics",
        json={"metric": "supply", "networks": [str(own.id), str(other.id)]},
    )

    assert res.status_code == 404, res.text


def test_an_unknown_network_is_404(app: FastAPI, db: Session) -> None:
    _viewer(app, db)

    res = TestClient(app).post(
        "/statistics",
        json={"metric": "supply", "networks": [str(uuid.uuid4())]},
    )

    assert res.status_code == 404, res.text


def test_viewer_may_read(
    app: FastAPI, db: Session, tmp_path: Path, solved_network
) -> None:
    project = add_project(db, add_user(db))
    network = _row(db, project, tmp_path, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        "/statistics",
        json={"metric": "installed_capacity", "networks": [str(network.id)]},
    )

    assert res.status_code == 200, res.text


def test_network_without_record_is_404(app: FastAPI, db: Session) -> None:
    project = _viewer(app, db)
    network = add_network(db, project)

    res = TestClient(app).post(
        "/statistics",
        json={"metric": "installed_capacity", "networks": [str(network.id)]},
    )

    assert res.status_code == 404, res.text


def test_oversized_result_is_422_with_the_row_count(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    solved_network,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _viewer(app, db)
    network = _row(db, project, tmp_path, solved_network)
    monkeypatch.setattr(statistics_service, "MAX_ROWS", 2)
    query = {
        "metric": "supply",
        "networks": [str(network.id)],
        "groupby_time": "none",
    }
    rows = len(
        compute_statistics(StatisticsQuery(**query), [Path(network.record_path)]).frame
    )
    assert rows > 2

    res = TestClient(app).post("/statistics", json=query)

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == (
        f"the result has {rows} rows, above the 2 limit; group or filter it further"
    )


def test_the_row_limit_is_a_hundred_thousand() -> None:
    assert statistics_service.MAX_ROWS == 100_000


def test_non_finite_values_are_null() -> None:
    from pypsa_app.backend.services.statistics.service import _cell

    assert _cell(float("nan")) is None
    assert _cell(float("inf")) is None
    assert _cell(pd.NaT) is None
    assert _cell(1.5) == 1.5
    assert _cell(pd.Timestamp("2024-01-01")) == "2024-01-01T00:00:00"
