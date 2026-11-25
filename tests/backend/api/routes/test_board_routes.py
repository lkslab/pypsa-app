"""The board routes: read a record's board, hide a figure, restore it."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.boards import router as boards_router
from pypsa_app.backend.models import Project, ProjectRole, Run, RunStatus
from tests.support.agent_monitors import add_run
from tests.support.networks import (
    add_project_record,
    example_network,
    solved,
    stamp_run_record,
)
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from tests.support.networks import RecordedNetwork


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((boards_router, "/projects"),)


def board_url(record: RecordedNetwork, tail: str = "") -> str:
    return f"/projects/{record.project_id}/boards/network{tail}"


def solved_record(db: Session) -> RecordedNetwork:
    return add_project_record(
        db, admin_user(db), solved(example_network("ac_dc_meshed"))
    )


def test_get_returns_the_catalogue_figures_of_a_solved_record(
    app: FastAPI, db: Session
) -> None:
    record = solved_record(db)

    res = TestClient(app).get(board_url(record), params={"scope_id": record.path})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["scope_id"] == record.path
    assert body["figures"]
    assert all(f["origin"] == "catalogue" for f in body["figures"])


def test_an_unsolved_record_has_no_figures(app: FastAPI, db: Session) -> None:
    record = add_project_record(db, admin_user(db), example_network("ac_dc_meshed"))

    res = TestClient(app).get(board_url(record), params={"scope_id": record.path})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["figures"] == []
    assert body["skipped"][0]["skipped"] == "UNSOLVED"


def test_an_unknown_network_is_a_404(app: FastAPI, db: Session) -> None:
    record = solved_record(db)

    res = TestClient(app).get(board_url(record), params={"scope_id": "nope.record"})

    assert res.status_code == 404


def test_a_viewer_cannot_delete_an_entry(app: FastAPI, db: Session) -> None:
    record = solved_record(db)
    client = TestClient(app)
    first = client.get(board_url(record), params={"scope_id": record.path}).json()[
        "figures"
    ][0]
    viewer = add_user(db)
    assert record.project is not None
    add_member(db, record.project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = client.delete(
        board_url(record, f"/entries/{first['entry_id']}"),
        params={"scope_id": record.path},
    )

    assert res.status_code == 403


def test_delete_then_restore_round_trips_the_board(app: FastAPI, db: Session) -> None:
    record = solved_record(db)
    client = TestClient(app)
    params = {"scope_id": record.path}
    before = client.get(board_url(record), params=params).json()
    slot = next(f for f in before["figures"] if f["slug"])

    removed = client.delete(
        board_url(record, f"/entries/{slot['entry_id']}"), params=params
    )
    assert removed.status_code == 200, removed.text
    assert [h["slug"] for h in removed.json()["hidden"]] == [slot["slug"]]
    assert slot["entry_id"] not in [f["entry_id"] for f in removed.json()["figures"]]

    restored = client.post(
        board_url(record, "/restore"), params={**params, "slug": slot["slug"]}
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["hidden"] == []
    assert [f["entry_id"] for f in restored.json()["figures"]] == [
        f["entry_id"] for f in before["figures"]
    ]


def run_board(db: Session) -> tuple[str, str]:
    """A project with one run, as its id and the run's id."""
    project = add_project(db, admin_user(db))
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        configfile="config/test.yaml",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    return project.id, str(run.id)


def test_get_on_a_run_answers_its_empty_board(app: FastAPI, db: Session) -> None:
    project_id, run_id = run_board(db)

    res = TestClient(app).get(
        f"/projects/{project_id}/boards/run", params={"scope_id": run_id}
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["scope_kind"], body["scope_id"]) == ("run", run_id)
    assert body["figures"] == []
    assert body["name"] == "config/test.yaml"


def test_an_unknown_run_is_a_404(app: FastAPI, db: Session) -> None:
    project_id, _ = run_board(db)

    res = TestClient(app).get(
        f"/projects/{project_id}/boards/run", params={"scope_id": str(uuid.uuid4())}
    )

    assert res.status_code == 404


def test_a_viewer_cannot_delete_a_run_entry(app: FastAPI, db: Session) -> None:
    project_id, run_id = run_board(db)
    viewer = add_user(db)
    add_member(db, db.get(Project, project_id), viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).delete(
        f"/projects/{project_id}/boards/run/entries/anything",
        params={"scope_id": run_id},
    )

    assert res.status_code == 403


def test_restore_on_a_run_is_a_404(app: FastAPI, db: Session) -> None:
    project_id, run_id = run_board(db)

    res = TestClient(app).post(
        f"/projects/{project_id}/boards/run/restore",
        params={"scope_id": run_id, "slug": "anything"},
    )

    assert res.status_code == 404


GRID = {"source": "grid", "query": {}, "files": ["data/a.csv"]}


def test_add_then_reorder_then_read_a_map_board(app: FastAPI, db: Session) -> None:
    project_id, _ = run_board(db)
    project = db.get(Project, project_id)
    put_file(project, "data/a.csv")
    put_file(project, "data/b.csv")
    client = TestClient(app)
    base = f"/projects/{project_id}/boards/map"
    params = {"scope_id": str(project_id)}

    first = client.post(
        f"{base}/entries",
        params=params,
        json={"definition": GRID, "title": "A"},
    )
    second = client.post(
        f"{base}/entries",
        params=params,
        json={
            "definition": {**GRID, "files": ["data/b.csv"]},
            "title": "B",
            "caption": "second",
        },
    )

    assert first.status_code == 200, first.text
    ids = [f["entry_id"] for f in second.json()["figures"]]
    assert [f["title"] for f in second.json()["figures"]] == ["A", "B"]
    reordered = client.put(
        f"{base}/order", params=params, json={"entry_ids": ids[::-1]}
    )
    assert [f["title"] for f in reordered.json()["figures"]] == ["B", "A"]
    read = client.get(base, params=params)
    assert read.status_code == 200
    assert read.json()["name"] == "Map"
    assert [f["origin"] for f in read.json()["figures"]] == ["added", "added"]


def test_the_map_routes_refuse_bad_bodies(app: FastAPI, db: Session) -> None:
    project_id, _ = run_board(db)
    client = TestClient(app)
    base = f"/projects/{project_id}/boards/map"
    params = {"scope_id": str(project_id)}

    empty_title = client.post(
        f"{base}/entries", params=params, json={"definition": GRID, "title": ""}
    )
    partial = client.put(f"{base}/order", params=params, json={"entry_ids": ["x"]})
    foreign = client.get(base, params={"scope_id": str(uuid.uuid4())})

    assert empty_title.status_code == 422
    assert partial.status_code == 422
    assert foreign.status_code == 404


def test_a_viewer_cannot_add_or_reorder_on_the_map(app: FastAPI, db: Session) -> None:
    project_id, _ = run_board(db)
    viewer = add_user(db)
    add_member(db, db.get(Project, project_id), viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    client = TestClient(app)
    base = f"/projects/{project_id}/boards/map"
    params = {"scope_id": str(project_id)}

    added = client.post(
        f"{base}/entries", params=params, json={"definition": GRID, "title": "A"}
    )
    ordered = client.put(f"{base}/order", params=params, json={"entry_ids": []})

    assert added.status_code == 403
    assert ordered.status_code == 403


def compare_run(db: Session, count: int = 3) -> tuple[str, str]:
    """A project with a run of `count` solved member records."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project=project)
    for i in range(count):
        stamp_run_record(project, run, f"m{i}.nc", name=f"m{i}")
    return project.id, str(run.id)


def test_get_on_a_compare_run_answers_its_catalogue(app: FastAPI, db: Session) -> None:
    project_id, run_id = compare_run(db)

    res = TestClient(app).get(
        f"/projects/{project_id}/boards/compare", params={"scope_id": run_id}
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["scope_kind"], body["scope_id"]) == ("compare", run_id)
    assert body["figures"]


def test_an_unknown_compare_run_is_a_404(app: FastAPI, db: Session) -> None:
    project_id, _ = compare_run(db)

    res = TestClient(app).get(
        f"/projects/{project_id}/boards/compare",
        params={"scope_id": str(uuid.uuid4())},
    )

    assert res.status_code == 404


def test_remove_and_restore_on_a_compare_board(app: FastAPI, db: Session) -> None:
    project_id, run_id = compare_run(db)
    client = TestClient(app)
    base = f"/projects/{project_id}/boards/compare"
    params = {"scope_id": run_id}
    before = client.get(base, params=params).json()
    slot = next(f for f in before["figures"] if f["slug"])

    removed = client.delete(f"{base}/entries/{slot['entry_id']}", params=params)
    assert removed.status_code == 200, removed.text
    assert [h["slug"] for h in removed.json()["hidden"]] == [slot["slug"]]

    restored = client.post(f"{base}/restore", params={**params, "slug": slot["slug"]})
    assert restored.status_code == 200, restored.text
    assert restored.json()["hidden"] == []


def test_a_viewer_cannot_remove_or_restore_on_a_compare_board(
    app: FastAPI, db: Session
) -> None:
    project_id, run_id = compare_run(db)
    viewer = add_user(db)
    add_member(db, db.get(Project, project_id), viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    client = TestClient(app)
    base = f"/projects/{project_id}/boards/compare"

    assert client.get(base, params={"scope_id": run_id}).status_code == 200
    assert (
        client.delete(f"{base}/entries/x", params={"scope_id": run_id}).status_code
        == 403
    )
    assert (
        client.post(
            f"{base}/restore", params={"scope_id": run_id, "slug": "x"}
        ).status_code
        == 403
    )
