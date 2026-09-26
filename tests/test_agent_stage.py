"""The study stage a session is in, read off its specs and its bundle runs."""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    User,
    UserRole,
)
from pypsa_app.backend.referee.specs import specs_scaffold
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import llm, turns
from pypsa_app.backend.services.agent.stage import session_stage, study_stage
from pypsa_app.backend.services.agent.turn_spec import build_turn_request
from pypsa_app.backend.services.projects.workdir import (
    create_session_dir,
    project_dir,
    submission_file_relpath,
)
from tests.helpers.agent import make_turn_spec
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.test_referee_specs import GOOD_SPECS


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The db fixture wants an app; a bare server-mode one, no routes needed."""
    return app_factory(mode="server", agent_service_secret="test-secret")


def _user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.MEMBER)
    db.add(user)
    db.commit()
    return user


def _session(db: Session, user: User) -> tuple[Project, AgentSession]:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return project, session


def _materialize(project: Project) -> None:
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)


def _write_specs(project: Project, session: AgentSession, text: str) -> None:
    _materialize(project)
    sdir = create_session_dir(project, session.id)
    (sdir / "specs.yaml").write_text(text)


def _run(
    db: Session,
    user: User,
    project: Project,
    session: AgentSession,
    *,
    kind: str = "bundle",
    status: RunStatus = RunStatus.COMPLETED,
    submission: int = 1,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile=(
            submission_file_relpath(session.id, submission, "config.yaml")
            if kind == "bundle"
            else "config.yaml"
        ),
        kind=kind,
        status=status,
    )
    db.add(run)
    db.commit()
    return run


def test_no_specs_is_scoping(db: Session) -> None:
    project, session = _session(db, _user(db))

    assert study_stage(db, project, session.id) == "scoping"


def test_the_scaffold_specs_is_scoping(db: Session) -> None:
    project, session = _session(db, _user(db))
    _write_specs(project, session, specs_scaffold())

    assert study_stage(db, project, session.id) == "scoping"


def test_an_unparsable_specs_is_scoping(db: Session) -> None:
    project, session = _session(db, _user(db))
    _write_specs(project, session, "keys: [not: valid")

    assert study_stage(db, project, session.id) == "scoping"


def test_every_pre_bundle_key_settled_is_pre_bundle(db: Session) -> None:
    """GOOD_SPECS's null emissions target counts as settled, as the referee says."""
    project, session = _session(db, _user(db))
    _write_specs(project, session, GOOD_SPECS)

    assert study_stage(db, project, session.id) == "pre-bundle"


def test_a_running_submission_leaves_the_session_at_pre_bundle(
    db: Session,
) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_specs(project, session, GOOD_SPECS)
    _run(db, user, project, session, status=RunStatus.RUNNING)

    assert study_stage(db, project, session.id) == "pre-bundle"


def test_a_settled_submission_is_post_oracle_even_with_a_failure(
    db: Session,
) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_specs(project, session, GOOD_SPECS)
    _run(db, user, project, session, status=RunStatus.FAILED)

    assert study_stage(db, project, session.id) == "post-oracle"


def test_a_completed_bundle_run_is_post_oracle(db: Session) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_specs(project, session, GOOD_SPECS)
    _run(db, user, project, session)

    assert study_stage(db, project, session.id) == "post-oracle"


def test_a_running_resubmission_keeps_the_earlier_settled_set(db: Session) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_specs(project, session, GOOD_SPECS)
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


def test_session_stage_reads_the_sessions_project(db: Session) -> None:
    user = _user(db)
    project, session = _session(db, user)
    _write_specs(project, session, GOOD_SPECS)

    assert session_stage(db, session) == "pre-bundle"


def test_build_turn_request_stage_follows_the_bundle_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turns.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turns.settings, "agent_app_url", "http://app:8000")
    llm._discovery_cache.clear()
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})
    seed_agent_models(db, "default-model")
    user = _user(db)
    project, session = _session(db, user)
    _run(db, user, project, session)

    request = build_turn_request(
        db,
        make_turn_spec(
            session_id=session.id,
            user_id=user.id,
            project_id=project.id,
            workflow_url="https://github.com/PyPSA/pypsa-eur",
            workdir=Path("/data/projects/x"),
        ),
    )

    assert request.project is not None
    assert request.project.stage == "post-oracle"
