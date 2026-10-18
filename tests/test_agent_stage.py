"""The study stage a session is in, read off its specs and its bundle runs."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from agent_contract.schemas import TurnRequest
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tools import project_instructions
from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    project_dir,
)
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
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import artifacts, llm, turn_spec
from pypsa_app.backend.services.agent.stage import (
    SETTLED,
    latest_bundle_run_id,
    session_stage,
)
from pypsa_app.backend.services.agent.turn_spec import build_turn_request
from runner.percall.models import ExecConfig
from tests.helpers.agent import make_turn_spec, run_context, tool_names
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.test_agent_artifacts import _SPECS_WITHOUT_EMISSIONS
from tests.test_referee_specs import GOOD_SPECS

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The db fixture wants an app; a bare server-mode one, no routes needed."""
    return app_factory(mode="server", agent_service_secret="test-secret")


EUR_URL = "https://github.com/lkslab/pypsa-eur"
FIXTURE_URL = "http://gitserver/workflow.git"


def _session(
    db: Session, workflow_url: str | None = EUR_URL
) -> tuple[User, Project, AgentSession]:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.MEMBER)
    project = Project(name="p", workflow_url=workflow_url)
    project.members.append(ProjectMember(user=user, role=ProjectRole.OWNER))
    db.add_all([user, project])
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return user, project, session


def _write_specs(project: Project, session: AgentSession, text: str) -> None:
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)
    (create_session_dir(project, session.id) / "specs.yaml").write_text(text)


def _run(
    db: Session,
    project: Project,
    session: AgentSession,
    status: RunStatus,
    *,
    kind: str = "bundle",
    age: int = 0,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        agent_session_id=session.id,
        workflow="https://example.invalid/wf",
        configfile="config.yaml",
        kind=kind,
        status=status,
        created_at=_T0 + timedelta(minutes=age),
    )
    db.add(run)
    db.commit()
    return run


def test_no_specs_is_scoping(db: Session) -> None:
    _, _, session = _session(db)
    assert session_stage(db, session) == "scoping"


def test_failing_specs_is_scoping(db: Session) -> None:
    _, project, session = _session(db)
    _write_specs(project, session, "keys: [not: valid")
    assert session_stage(db, session) == "scoping"


def test_valid_specs_missing_a_pre_bundle_key_is_scoping(db: Session) -> None:
    _, project, session = _session(db)
    _write_specs(project, session, _SPECS_WITHOUT_EMISSIONS)
    assert session_stage(db, session) == "scoping"


_CORE_SPECS = """
schema_version: "1"
keys:
  question:
    value: "How much does the workflow's baseline cost?"
    why: "the user's framing, kept verbatim"
  model:
    value: workflow
    why: "the project's own workflow"
  extraction:
    value: "system cost"
    why: "the number that answers the question"
  scenarios:
    value: null
    why: "one case: the question asks for a level"
  policy:
    value: "no policy in scope"
    why: "the question is about a baseline"
"""


def test_unprofiled_project_reaches_pre_bundle_on_core_keys_alone(
    db: Session,
) -> None:
    _, project, session = _session(db, FIXTURE_URL)
    _write_specs(project, session, _CORE_SPECS)
    assert session_stage(db, session) == "pre-bundle"


def test_profiled_project_needs_the_profiled_keys_for_pre_bundle(
    db: Session,
) -> None:
    _, project, session = _session(db)
    _write_specs(project, session, _CORE_SPECS)
    assert session_stage(db, session) == "scoping"


def test_a_project_without_a_workflow_needs_the_default_profiles_keys(
    db: Session,
) -> None:
    _, project, session = _session(db, None)
    _write_specs(project, session, _CORE_SPECS)
    assert session_stage(db, session) == "scoping"


def test_passing_specs_is_pre_bundle(db: Session) -> None:
    _, project, session = _session(db)
    _write_specs(project, session, GOOD_SPECS)
    assert session_stage(db, session) == "pre-bundle"


@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED]
)
def test_a_settled_bundle_run_is_post_oracle(db: Session, status: RunStatus) -> None:
    _, project, session = _session(db)
    _run(db, project, session, status)
    assert session_stage(db, session) == "post-oracle"


def test_a_cancelled_bundle_run_leaves_pre_bundle(db: Session) -> None:
    _, project, session = _session(db)
    _write_specs(project, session, GOOD_SPECS)
    _run(db, project, session, RunStatus.CANCELLED)
    assert session_stage(db, session) == "pre-bundle"


def test_a_newer_running_run_keeps_the_earlier_settled_one(db: Session) -> None:
    _, project, session = _session(db)
    done = _run(db, project, session, RunStatus.COMPLETED, age=0)
    _run(db, project, session, RunStatus.RUNNING, age=1)
    assert session_stage(db, session) == "post-oracle"
    assert latest_bundle_run_id(db, session.id, SETTLED) == str(done.id)


def test_latest_settled_skips_cancelled_and_other_kinds(db: Session) -> None:
    _, project, session = _session(db)
    failed = _run(db, project, session, RunStatus.FAILED, age=0)
    _run(db, project, session, RunStatus.CANCELLED, age=1)
    _run(db, project, session, RunStatus.COMPLETED, kind="workflow", age=2)
    assert latest_bundle_run_id(db, session.id, SETTLED) == str(failed.id)


def test_no_settled_run_is_none(db: Session) -> None:
    _, _, session = _session(db)
    assert latest_bundle_run_id(db, session.id, SETTLED) is None


def test_build_turn_request_carries_the_stage(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_spec.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turn_spec.settings, "agent_app_url", "http://app:8000")
    llm._discovery_cache.clear()
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})
    seed_agent_models(db, "default-model")
    user, project, session = _session(db)
    _write_specs(project, session, GOOD_SPECS)

    request = build_turn_request(
        db,
        make_turn_spec(
            session_id=session.id,
            user_id=user.id,
            project_id=project.id,
            workdir=Path("/data/projects/x"),
        ),
    )

    assert request.project is not None
    assert request.project.stage == "pre-bundle"


def test_a_turn_without_a_project_has_no_stage() -> None:
    request = TurnRequest.model_validate(
        {
            "session_id": "s",
            "message_id": "m",
            "user_id": "u",
            "prompt": "hi",
            "history": [],
            "roles": {"chat": {"model": "x", "api_key": "k", "base_url": "http://m"}},
            "app": {"base_url": "http://a", "turn_token": "t"},
        }
    )
    assert request.project is None


async def test_a_study_session_walks_through_its_stages(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_spec.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turn_spec.settings, "agent_app_url", "http://app:8000")
    llm._discovery_cache.clear()
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})
    seed_agent_models(db, "default-model")
    user, project, session = _session(db)
    exec_config = ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )
    results_tools = {"close_study"}

    async def next_turn(*, study: bool = True) -> tuple[str, set[str], str]:
        """Stage, visible tools and project instructions of the next turn."""
        request = build_turn_request(
            db,
            make_turn_spec(
                session_id=session.id,
                user_id=user.id,
                project_id=project.id,
                workdir=Path("/data/projects/x"),
                skills=("study",) if study else (),
            ),
        )
        assert request.project is not None
        async with httpx.AsyncClient() as http:
            deps = TurnDeps(
                app_base_url="http://app:8000",
                turn_token="tok",
                http=http,
                project=request.project,
                exec_config=exec_config,
                skills=set(request.skills),
            )
            names = await tool_names(deps)
        text = project_instructions(run_context(deps))
        return str(request.project.stage), names, text

    stage, names, text = await next_turn()
    assert stage == "scoping"
    assert not {"submit_bundle", *results_tools} & names
    assert "at the scoping stage" in text

    _write_specs(project, session, GOOD_SPECS)
    stage, names, text = await next_turn()
    assert stage == "pre-bundle"
    assert "submit_bundle" in names
    assert not results_tools & names
    assert "at the pre-bundle stage" in text
    assert artifacts.check_artifacts(db, session).stage == "pre-bundle"

    _run(db, project, session, RunStatus.CANCELLED, age=1)
    stage, names, _ = await next_turn()
    assert stage == "pre-bundle"
    assert not results_tools & names

    _run(db, project, session, RunStatus.FAILED, age=2)
    stage, names, text = await next_turn()
    assert stage == "post-oracle"
    assert {"submit_bundle", *results_tools} <= names
    assert "at the post-oracle stage" in text
    check = artifacts.check_artifacts(db, session)
    assert check.stage == "post-oracle"
    assert check.run_prefix is None

    stage, names, text = await next_turn(study=False)
    assert "close_study" not in names
    assert "study is at the" not in text


def _turn_for(
    db: Session, monkeypatch: pytest.MonkeyPatch, workflow_url: str | None
) -> TurnRequest:
    monkeypatch.setattr(turn_spec.settings, "agent_service_secret", "test-secret")
    monkeypatch.setattr(turn_spec.settings, "agent_app_url", "http://app:8000")
    llm._discovery_cache.clear()
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": "default-model"}]})
    seed_agent_models(db, "default-model")
    user, project, session = _session(db, workflow_url)
    return build_turn_request(
        db,
        make_turn_spec(
            session_id=session.id,
            user_id=user.id,
            project_id=project.id,
            workflow_url=workflow_url,
            workdir=Path("/data/projects/x"),
        ),
    )


async def _project_text(request: TurnRequest) -> str:
    assert request.project is not None
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=request.project,
        )
        return project_instructions(run_context(deps))


async def test_a_profiled_project_turn_carries_its_knowledge_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _turn_for(db, monkeypatch, EUR_URL)

    assert request.knowledge is not None
    assert request.knowledge.model == "pypsa-eur"
    assert request.project is not None
    assert request.project.profiled
    assert request.project.workflow_model == "pypsa-eur"
    text = await _project_text(request)
    assert f"a checkout of {EUR_URL} (pypsa-eur)" in text
    assert "no profile" not in text


async def test_an_unprofiled_project_turn_has_no_knowledge_model(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _turn_for(db, monkeypatch, FIXTURE_URL)

    assert request.knowledge is not None
    assert request.knowledge.root
    assert request.knowledge.model is None
    assert request.project is not None
    assert not request.project.profiled
    assert request.project.workflow_model == "workflow"
    text = await _project_text(request)
    assert TREE.render("unprofiled", model="workflow") in text


def test_a_project_without_a_workflow_takes_the_default_profile(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_spec.settings, "default_workflow", "pypsa-eur")
    request = _turn_for(db, monkeypatch, None)

    assert request.knowledge is not None
    assert request.knowledge.model == "pypsa-eur"
    assert request.project is not None
    assert request.project.workflow_model is None
    assert not request.project.profiled
