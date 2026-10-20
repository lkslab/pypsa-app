"""`POST /statistics`: thin HTTP over the engine, shape and equality with it."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.statistics import router as statistics_router
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.statistics import service as statistics_service
from pypsa_app.backend.workdir.workdir import project_dir
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from tests.helpers.networks import add_record_network, dispatch_network, solved
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((statistics_router, "/statistics"))


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


def _row(project, network) -> str:
    return add_record_network(
        project, f"networks/{uuid.uuid4().hex[:8]}.record", network
    )


def _dir(project, rel: str) -> Path:
    return project_dir(project) / rel


def _body(project_id: str | None, networks: list[str], **query: object) -> dict:
    """The route's body: `{project_id, networks, query}`."""
    body: dict = {"networks": networks, "query": query}
    if project_id is not None:
        body["project_id"] = project_id
    return body


def _viewer(app: FastAPI, db: Session):
    user = add_user(db)
    project = add_project(db, user)
    authenticate_as(app, user)
    return project


def test_route_equals_the_engine_for_two_networks(
    app: FastAPI, db: Session, solved_network
) -> None:
    project = _viewer(app, db)
    first = _row(project, solved_network)
    second = _row(project, solved_network)
    ids = [second, first]

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), ids, metric="supply", groupby_time="none"),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    query = StatisticsQuery(metric="supply", networks=ids, groupby_time="none")
    expected = compute_statistics(query, [_dir(project, second), _dir(project, first)])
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
    app: FastAPI, db: Session, solved_network
) -> None:
    project = _viewer(app, db)
    network = _row(project, solved_network)

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), [network], metric="supply", groupby=["nonsense"]),
    )

    assert res.status_code == 422, res.text
    assert "unknown grouper 'nonsense'" in res.json()["detail"]
    assert "known groupers" in res.json()["detail"]


def test_another_users_network_is_404(
    app: FastAPI, db: Session, solved_network
) -> None:
    owner_project = add_project(db, add_user(db))
    network = _row(owner_project, solved_network)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(owner_project.id), [network], metric="supply"),
    )

    assert res.status_code == 404, res.text


def test_a_list_with_another_users_network_is_404(
    app: FastAPI, db: Session, solved_network
) -> None:
    project = _viewer(app, db)
    own = _row(project, solved_network)
    other_project = add_project(db, add_user(db))
    other = _row(other_project, solved_network)

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), [own, other], metric="supply"),
    )

    assert res.status_code == 404, res.text


def test_an_unknown_network_is_404(app: FastAPI, db: Session) -> None:
    project = _viewer(app, db)

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), ["networks/none.record"], metric="supply"),
    )

    assert res.status_code == 404, res.text


def test_viewer_may_read(app: FastAPI, db: Session, solved_network) -> None:
    project = add_project(db, add_user(db))
    network = _row(project, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), [network], metric="installed_capacity"),
    )

    assert res.status_code == 200, res.text


@pytest.mark.parametrize("path", ["../escape.record", ".pypsa-app/x.record", "/abs"])
def test_a_path_outside_the_visible_workdir_is_404(
    app: FastAPI, db: Session, path: str
) -> None:
    project = _viewer(app, db)

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), [path], metric="installed_capacity"),
    )

    assert res.status_code == 404, res.text


def test_a_body_without_a_project_is_422(app: FastAPI, db: Session) -> None:
    _viewer(app, db)

    res = TestClient(app).post(
        "/statistics",
        json=_body(None, ["a.record"], metric="installed_capacity"),
    )

    assert res.status_code == 422, res.text


def test_oversized_result_is_422_with_the_row_count(
    app: FastAPI,
    db: Session,
    solved_network,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _viewer(app, db)
    network = _row(project, solved_network)
    monkeypatch.setattr(statistics_service, "MAX_ROWS", 2)
    query = {"metric": "supply", "groupby_time": "none"}
    rows = len(
        compute_statistics(
            StatisticsQuery(networks=[network], **query), [_dir(project, network)]
        ).frame
    )
    assert rows > 2

    res = TestClient(app).post(
        "/statistics", json=_body(str(project.id), [network], **query)
    )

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


def test_a_stale_record_is_a_409_through_the_recordstats_handler(
    app: FastAPI, db: Session, solved_network
) -> None:
    project = _viewer(app, db)
    network = _row(project, solved_network)
    manifest = _dir(project, network) / "manifest.json"
    body = json.loads(manifest.read_text())
    body["meta"]["pypsa"].pop("attributes")
    manifest.write_text(json.dumps(body))

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), [network], metric="supply"),
    )

    assert res.status_code == 409, res.text
    assert res.json() == {
        "detail": "the network was stored by an older app version; re-import it"
    }


def test_an_option_the_metric_does_not_take_is_422(
    app: FastAPI, db: Session, solved_network
) -> None:
    project = _viewer(app, db)
    network = _row(project, solved_network)

    res = TestClient(app).post(
        "/statistics",
        json=_body(str(project.id), [network], metric="supply", storage=True),
    )

    assert res.status_code == 422, res.text
    assert "storage: is not an option of supply" in res.json()["detail"]


def test_the_old_flat_body_is_422(app: FastAPI, db: Session, solved_network) -> None:
    project = _viewer(app, db)
    network = _row(project, solved_network)

    res = TestClient(app).post(
        "/statistics",
        json={
            "metric": "supply",
            "project_id": str(project.id),
            "networks": [network],
        },
    )

    assert res.status_code == 422, res.text
