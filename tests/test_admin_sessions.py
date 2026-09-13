"""HTTP-seam tests for the admin assistant-session endpoints, GET (list every
session, across every user and project, no messages) and DELETE (bypasses
session privacy, ``services.agent.session.delete_agent_session``).
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentSession, Project, ProjectRole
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


def add_session(db: Session, project: Project, name: str = "chat") -> AgentSession:
    session = AgentSession(user_id=project.user_id, project_id=project.id, name=name)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


# --- GET /admin/sessions ------------------------------------------------------


def test_admin_lists_sessions_across_users_and_projects(
    app: FastAPI, db: Session
) -> None:
    add_session(db, add_project(db, add_user(db), name="private-a"))
    add_session(db, add_project(db, add_user(db), name="private-b"))

    res = TestClient(app).get("/admin/sessions")

    assert res.status_code == 200
    assert res.json()["meta"]["total"] == 2


def test_admin_session_listing_never_carries_messages(
    app: FastAPI, db: Session
) -> None:
    session = add_session(db, add_project(db, add_user(db)))

    res = TestClient(app).get("/admin/sessions")

    assert res.status_code == 200
    [row] = [s for s in res.json()["data"] if s["id"] == str(session.id)]
    assert "messages" not in row
    assert row["project_id"] == str(session.project_id)
    assert row["user_id"] == str(session.user_id)


def test_admin_sessions_filter_q_matches_by_name(app: FastAPI, db: Session) -> None:
    add_session(db, add_project(db, add_user(db)), name="Grid study")
    add_session(db, add_project(db, add_user(db)), name="Other chat")

    res = TestClient(app).get(
        "/admin/sessions", params={"filter_q": '{"type": "text", "value": "Grid"}'}
    )

    assert res.status_code == 200
    assert [s["name"] for s in res.json()["data"]] == ["Grid study"]


def test_admin_list_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/admin/sessions")

    assert res.status_code == 403


# --- DELETE /admin/sessions/{id} ---------------------------------------------


def test_admin_delete_removes_a_session(app: FastAPI, db: Session) -> None:
    session = add_session(db, add_project(db, add_user(db)))
    session_id = session.id

    res = TestClient(app).delete(f"/admin/sessions/{session_id}")

    assert res.status_code == 204
    with new_session() as fresh:
        assert fresh.get(AgentSession, session_id) is None


def test_admin_delete_unknown_session_is_404(app: FastAPI) -> None:
    res = TestClient(app).delete(f"/admin/sessions/{uuid.uuid4()}")

    assert res.status_code == 404


def test_admin_delete_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    session = add_session(db, add_project(db, add_user(db)))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/admin/sessions/{session.id}")

    assert res.status_code == 403


def test_admin_delete_emits_the_audit_event(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    session = add_session(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.api.deps"):
        res = TestClient(app).delete(f"/admin/sessions/{session.id}")

    assert res.status_code == 204
    [record] = [r for r in caplog.records if r.message == "Admin override"]
    assert record.admin_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == "delete session"


def test_admin_deleting_a_session_in_a_project_it_is_a_member_of_is_not_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, ProjectRole.EDITOR)
    session = add_session(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.api.deps"):
        res = TestClient(app).delete(f"/admin/sessions/{session.id}")

    assert res.status_code == 204
    assert not [r for r in caplog.records if r.message == "Admin override"]


def test_admin_holding_only_a_viewer_row_still_deletes_and_is_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """A VIEWER membership row resolves ``via_admin=False``, but PROJECTS_MANAGE_ALL
    is still what makes this delete possible, so it must be audited too."""
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, ProjectRole.VIEWER)
    session = add_session(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.api.deps"):
        res = TestClient(app).delete(f"/admin/sessions/{session.id}")

    assert res.status_code == 204
    [record] = [r for r in caplog.records if r.message == "Admin override"]
    assert record.admin_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == "delete session"


def test_admin_messages_route_is_gone(app: FastAPI, db: Session) -> None:
    """Admin sessions expose no messages route, reading a message body stays
    off-limits even to PROJECTS_MANAGE_ALL."""
    session = add_session(db, add_project(db, add_user(db)))

    res = TestClient(app).get(f"/admin/sessions/{session.id}/messages")

    assert res.status_code in (404, 405)
