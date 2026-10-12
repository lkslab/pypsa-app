"""`POST /projects/{id}/close-study`: a bundle run's study ends on a solved network."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.kernel.workdir import session_dir
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Run,
    RunStatus,
    User,
    utcnow,
)
from pypsa_app.backend.settings import settings
from tests.helpers.agent import mint_turn
from tests.helpers.networks import add_network
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(settings, "agent_service_secret", "test-secret")
    return app_factory((projects_router, "/projects"))


def _settle(project: Project, session: AgentSession, value: object) -> None:
    (session_dir(project, session.id) / "specs.yaml").write_text(
        'schema_version: "1"\n'
        "keys:\n"
        "  solved_network:\n"
        f"    value: {value}\n"
        "    why: the solved output\n"
    )


def _bundle_run(
    db: Session,
    project: Project,
    session: AgentSession,
    *,
    status: RunStatus = RunStatus.COMPLETED,
    kind: str = "bundle",
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        kind=kind,
        status=status,
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()
    return run


def _study_session(
    db: Session, owner: User, project: Project
) -> tuple[Project, AgentSession]:
    _token, session = mint_turn(db, owner, project)
    session.skills = ["study"]
    db.commit()
    return project, session


def _close(app: FastAPI, project: Project, run_id: uuid.UUID):
    return TestClient(app).post(
        f"/projects/{project.id}/close-study", json={"run_id": str(run_id)}
    )


def test_close_study_drops_the_study_skill_once_solved_network_is_ready(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    network = add_network(project)
    _settle(project, session, network)
    run = _bundle_run(db, project, session)
    authenticate_as(app, owner)

    res = _close(app, project, run.id)

    assert res.status_code == 204, res.text
    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []


def test_close_study_refuses_without_a_settled_solved_network(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    run = _bundle_run(db, project, session)
    authenticate_as(app, owner)

    res = _close(app, project, run.id)

    assert res.status_code == 409
    db.expire_all()
    assert db.get(AgentSession, session.id).skills == ["study"]


def test_close_study_refuses_a_solved_network_that_is_not_a_ready_record(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    _settle(project, session, "results/missing.record")
    run = _bundle_run(db, project, session)
    authenticate_as(app, owner)

    assert _close(app, project, run.id).status_code == 409


def test_close_study_refuses_a_path_into_another_project(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    foreign = add_network(add_project(db, owner, name="other"))
    _settle(project, session, foreign)
    run = _bundle_run(db, project, session)
    authenticate_as(app, owner)

    assert _close(app, project, run.id).status_code == 409


def test_close_study_of_a_run_in_another_project_is_422(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    other, session = _study_session(db, owner, add_project(db, owner, name="other"))
    run = _bundle_run(db, other, session)
    authenticate_as(app, owner)

    assert _close(app, project, run.id).status_code == 422
    assert _close(app, project, uuid.uuid4()).status_code == 422


@pytest.mark.parametrize(
    ("status", "kind"),
    [(RunStatus.RUNNING, "bundle"), (RunStatus.COMPLETED, "study")],
    ids=["not-completed", "not-a-bundle-run"],
)
def test_close_study_refuses_a_run_that_is_not_a_completed_bundle_run(
    app: FastAPI, db: Session, status: RunStatus, kind: str
) -> None:
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    _settle(project, session, add_network(project))
    run = _bundle_run(db, project, session, status=status, kind=kind)
    authenticate_as(app, owner)

    assert _close(app, project, run.id).status_code == 409
    db.expire_all()
    assert db.get(AgentSession, session.id).skills == ["study"]


def test_close_study_needs_an_editor(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    _settle(project, session, add_network(project))
    run = _bundle_run(db, project, session)
    viewer = add_user(db)
    add_member(db, project, viewer)
    authenticate_as(app, viewer)

    assert _close(app, project, run.id).status_code == 403


def test_close_study_with_no_specs_written_is_refused(
    app: FastAPI, db: Session
) -> None:
    """A session that never settled solved_network cannot close; the read may
    leave the empty scaffold behind (first-read scaffolding is by design)."""
    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    run = _bundle_run(db, project, session)
    authenticate_as(app, owner)

    res = _close(app, project, run.id)

    assert res.status_code == 409


def test_a_turn_that_loaded_study_before_a_close_persists_without_it(
    app: FastAPI, db: Session
) -> None:
    from datetime import timedelta

    from pypsa_app.backend.services.agent.skills import record_loads

    owner = add_user(db)
    project, session = _study_session(db, owner, add_project(db, owner))
    session.skills = []
    db.commit()
    network = add_network(project)
    _settle(project, session, network)
    run = _bundle_run(db, project, session)
    authenticate_as(app, owner)
    started = utcnow() - timedelta(seconds=5)
    parts = [
        {
            "type": "tool-call",
            "name": "load_skill",
            "args": {"skill": "study"},
            "summary": "{}",
        }
    ]

    assert _close(app, project, run.id).status_code == 204
    record_loads(db, session.id, parts, started)
    db.commit()

    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []
    # A later turn loading it again is not blocked by the earlier close.
    record_loads(db, session.id, parts, utcnow() + timedelta(seconds=5))
    db.commit()
    assert db.get(AgentSession, session.id).skills == ["study"]
