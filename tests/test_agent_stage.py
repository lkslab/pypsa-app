"""The study stage a session is in, read off its tracker and its bundle runs."""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Run,
    RunStatus,
    User,
    UserRole,
)
from pypsa_app.backend.referee.tracker import tracker_scaffold
from pypsa_app.backend.services.agent import turns
from pypsa_app.backend.services.agent.stage import session_stage, study_stage
from pypsa_app.backend.services.project_workdir import (
    ensure_session_dir,
    project_dir,
    scenario_run_reldir,
)
from tests.test_referee_tracker import GOOD_TRACKER


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The db fixture wants an app; a bare server-mode one, no routes needed."""
    return app_factory(mode="server", agent_service_secret="test-secret")


def _user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.USER)
    db.add(user)
    db.commit()
    return user


def _session(db: Session, user: User) -> tuple[Project, AgentSession]:
    project = Project(user_id=user.id, name="p")
    db.add(project)
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return project, session


def _materialize(project: Project) -> None:
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)


def _write_tracker(project: Project, session: AgentSession, text: str) -> None:
    _materialize(project)
    sdir = ensure_session_dir(project, session.id)
    (sdir / "tracker.yaml").write_text(text)


def _run(
    db: Session,
    user: User,
    project: Project,
    session: AgentSession,
    *,
    kind: str = "bundle",
    status: RunStatus = RunStatus.COMPLETED,
    submission: int = 1,
    scenario: str = "study",
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        user_id=user.id,
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile=(
            f"{scenario_run_reldir(session.id, submission, scenario)}/config.yaml"
            if kind == "bundle"
            else "config.yaml"
        ),
        kind=kind,
        status=status,
    )
    db.add(run)
    db.commit()
    return run


def test_no_tracker_is_scoping(db: Session) -> None:
    project, session = _session(db, _user(db))

    assert study_stage(db, project, session.id) == "scoping"


def test_the_scaffold_tracker_is_scoping(db: Session) -> None:
    project, session = _session(db, _user(db))
    _write_tracker(project, session, tracker_scaffold())

    assert study_stage(db, project, session.id) == "scoping"


def test_an_unparsable_tracker_is_scoping(db: Session) -> None:
    project, session = _session(db, _user(db))
    _write_tracker(project, session, "keys: [not: valid")

    assert study_stage(db, project, session.id) == "scoping"


def test_every_pre_bundle_key_settled_is_pre_bundle(db: Session) -> None:
    """GOOD_TRACKER's null emissions target counts as settled, as the referee says."""
    project, session = _session(db, _user(db))
    _write_tracker(project, session, GOOD_TRACKER)

    assert study_stage(db, project, session.id) == "pre-bundle"


def test_a_partly_settled_submission_leaves_the_session_at_pre_bundle(
    db: Session,
) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_tracker(project, session, GOOD_TRACKER)
    _run(db, user, project, session, scenario="reference", status=RunStatus.RUNNING)
    _run(db, user, project, session, scenario="tight", status=RunStatus.FAILED)

    assert study_stage(db, project, session.id) == "pre-bundle"


def test_a_settled_submission_is_post_oracle_even_with_a_failure(
    db: Session,
) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_tracker(project, session, GOOD_TRACKER)
    _run(db, user, project, session, scenario="reference")
    _run(db, user, project, session, scenario="tight", status=RunStatus.FAILED)

    assert study_stage(db, project, session.id) == "post-oracle"


def test_a_completed_bundle_run_is_post_oracle(db: Session) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_tracker(project, session, GOOD_TRACKER)
    _run(db, user, project, session)

    assert study_stage(db, project, session.id) == "post-oracle"


def test_a_running_resubmission_keeps_the_earlier_settled_set(db: Session) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_tracker(project, session, GOOD_TRACKER)
    _run(db, user, project, session, submission=1)
    _run(db, user, project, session, submission=2, status=RunStatus.RUNNING)

    assert study_stage(db, project, session.id) == "post-oracle"


def test_a_completed_run_of_another_kind_does_not_advance_the_stage(
    db: Session,
) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _run(db, user, project, session, kind="workflow")

    assert study_stage(db, project, session.id) == "scoping"


def test_session_stage_is_scoping_without_a_project(db: Session) -> None:
    user = _user(db)
    session = AgentSession(user_id=user.id)
    db.add(session)
    db.commit()

    assert session_stage(db, session) == "scoping"


def test_session_stage_reads_the_sessions_project(db: Session) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_tracker(project, session, GOOD_TRACKER)

    assert session_stage(db, session) == "pre-bundle"


def test_build_payload_stage_follows_the_bundle_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    user = _user(db)
    project, session = _session(db, user)
    _run(db, user, project, session)

    payload = turns._build_payload(
        session.id,
        uuid.uuid4(),
        user.id,
        [],
        project_id=project.id,
        workflow_url="https://github.com/PyPSA/pypsa-eur",
        workdir=Path("/data/projects/x"),
        db=db,
    )

    assert payload["project"]["stage"] == "post-oracle"
