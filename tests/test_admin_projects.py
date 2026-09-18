"""HTTP-seam tests for the admin project list endpoint, GET only.

Read-only: an admin acts on a project through the ordinary project routes,
each audited by ``require_project``, so there is no delete route here to
test.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import (
    AgentSession,
    Network,
    Project,
    Report,
    Run,
    User,
)
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


def add_network(db: Session, project: Project, name: str = "net") -> Network:
    network = Network(
        project_id=project.id,
        filename=f"{name}.nc",
        record_path=f"/nonexistent/{uuid.uuid4()}",
        name=name,
    )
    db.add(network)
    db.commit()
    return network


def add_run(db: Session, project: Project, workflow: str = "wf") -> Run:
    run = Run(id=uuid.uuid4(), project_id=project.id, workflow=workflow)
    db.add(run)
    db.commit()
    return run


def add_report(db: Session, project: Project, name: str = "rep") -> Report:
    report = Report(project_id=project.id, name=name)
    db.add(report)
    db.commit()
    return report


def add_session(
    db: Session, project: Project, owner: User, name: str = "sess"
) -> AgentSession:
    session = AgentSession(user_id=owner.id, project_id=project.id, name=name)
    db.add(session)
    db.commit()
    return session


# --- GET /admin/projects ------------------------------------------------------


def test_admin_list_by_plain_member_is_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/admin/projects")

    assert res.status_code == 403


def test_admin_lists_every_project_including_ones_not_a_member_of(
    app: FastAPI, db: Session
) -> None:
    add_project(db, add_user(db), name="not-mine")

    res = TestClient(app).get("/admin/projects")

    assert res.status_code == 200
    assert res.json()["meta"]["total"] == 1


def test_row_carries_owners_member_count_and_content_counts(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner, name="counted")
    viewer = add_user(db)
    add_member(db, project, viewer)
    add_network(db, project)
    add_network(db, project)
    add_run(db, project)
    add_report(db, project)
    add_report(db, project)
    add_report(db, project)
    add_session(db, project, owner)

    res = TestClient(app).get("/admin/projects")

    assert res.status_code == 200
    [row] = [p for p in res.json()["data"] if p["id"] == str(project.id)]
    assert [o["username"] for o in row["owners"]] == [owner.username]
    assert row["member_count"] == 2  # owner + viewer
    assert row["network_count"] == 2
    assert row["run_count"] == 1
    assert row["report_count"] == 3
    assert row["session_count"] == 1


def test_personal_projects_are_flagged(app: FastAPI, db: Session) -> None:
    add_project(db, add_user(db), name="Personal", is_personal=True)

    res = TestClient(app).get("/admin/projects")

    assert res.status_code == 200
    [row] = [p for p in res.json()["data"] if p["is_personal"]]
    assert row["is_personal"] is True


def test_instance_visible_is_reported_raw(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db), name="open", instance_visible=True)

    res = TestClient(app).get("/admin/projects")

    assert res.status_code == 200
    [row] = [p for p in res.json()["data"] if p["id"] == str(project.id)]
    assert row["instance_visible"] is True


def test_filter_q_text_search_narrows_by_name(app: FastAPI, db: Session) -> None:
    add_project(db, add_user(db), name="Grid study")
    add_project(db, add_user(db), name="Other project")

    res = TestClient(app).get(
        "/admin/projects", params={"filter_q": '{"type": "text", "value": "Grid"}'}
    )

    assert res.status_code == 200
    assert [p["name"] for p in res.json()["data"]] == ["Grid study"]


def test_sort_by_name_orders_the_page(app: FastAPI, db: Session) -> None:
    add_project(db, add_user(db), name="Zebra")
    add_project(db, add_user(db), name="Alpha")

    res = TestClient(app).get(
        "/admin/projects", params={"sort_by": "name", "sort_dir": "asc"}
    )

    assert res.status_code == 200
    names = [p["name"] for p in res.json()["data"]]
    assert names.index("Alpha") < names.index("Zebra")


def test_no_delete_route(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))

    res = TestClient(app).delete(f"/admin/projects/{project.id}")

    assert res.status_code in (404, 405)
