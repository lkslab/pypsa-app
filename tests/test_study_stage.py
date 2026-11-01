"""The study stage a session is in, read off its study row."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.agent.instructions import project_instructions
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    Study,
    StudyRun,
    User,
    UserRole,
    utcnow,
)
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import turn_input
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.services.study.edit import check_study
from pypsa_app.backend.services.study.stage import session_stage, study_stage
from pypsa_app.backend.workdir.paths import project_dir
from tests.helpers.agent import (
    bare_deps,
    instructions_text,
    local_exec,
    run_context,
    tool_names,
    turn_input_for,
)
from tests.helpers.agent_llm import seed_agent_models
from tests.helpers.study import (
    CORE_SPECS,
    EUR_URL,
    FIXTURE_URL,
    GOOD_SPECS,
    settle_all,
    study_for,
    study_run,
)

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.turn_input import TurnInput


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The db fixture wants an app; a bare server-mode one, no routes needed."""
    return app_factory(mode="server")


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


def _study(
    db: Session, session: AgentSession, specs: dict[str, Any] | None = None
) -> Study:
    study = study_for(db, session)
    return settle_all(db, study, specs) if specs is not None else study


def _settle_run(db: Session, run: Run, verdict: str = "pass") -> None:
    row = db.get(StudyRun, run.id)
    assert row is not None
    row.verdict = verdict
    row.settled_at = utcnow()
    db.commit()


def test_no_study_is_scoping(db: Session) -> None:
    _, _, session = _session(db)
    assert session_stage(db, session) == "scoping"


def test_a_study_without_specs_is_scoping(db: Session) -> None:
    _, _, session = _session(db)
    _study(db, session)
    assert session_stage(db, session) == "scoping"


def test_failing_specs_is_scoping(db: Session) -> None:
    _, _, session = _session(db)
    _study(db, session, {"question": {"value": "", "why": "verbatim"}})
    assert session_stage(db, session) == "scoping"


def test_valid_specs_missing_a_pre_bundle_key_is_scoping(db: Session) -> None:
    _, _, session = _session(db)
    _study(
        db, session, {k: v for k, v in GOOD_SPECS.items() if k != "emissions_target"}
    )
    assert session_stage(db, session) == "scoping"


def test_unprofiled_project_reaches_pre_bundle_on_core_keys_alone(
    db: Session,
) -> None:
    _, _, session = _session(db, FIXTURE_URL)
    _study(db, session, CORE_SPECS)
    assert session_stage(db, session) == "pre-bundle"


def test_profiled_project_needs_the_profiled_keys_for_pre_bundle(db: Session) -> None:
    _, _, session = _session(db)
    _study(db, session, CORE_SPECS)
    assert session_stage(db, session) == "scoping"


def test_a_project_without_a_workflow_needs_the_default_profiles_keys(
    db: Session,
) -> None:
    _, _, session = _session(db, None)
    _study(db, session, CORE_SPECS)
    assert session_stage(db, session) == "scoping"


def test_passing_specs_is_pre_bundle(db: Session) -> None:
    _, _, session = _session(db)
    _study(db, session, GOOD_SPECS)
    assert session_stage(db, session) == "pre-bundle"


@pytest.mark.parametrize("verdict", ["pass", "fail", "transient", "infra-error"])
def test_a_settled_verdict_row_is_post_oracle(db: Session, verdict: str) -> None:
    _, _, session = _session(db)
    study = _study(db, session)
    _settle_run(db, study_run(db, study=study), verdict)

    assert session_stage(db, session) == "post-oracle"


def test_an_unsettled_run_is_not_post_oracle(db: Session) -> None:
    _, _, session = _session(db)
    study = _study(db, session, GOOD_SPECS)
    study_run(db, study=study, status=RunStatus.RUNNING)

    assert session_stage(db, session) == "pre-bundle"


def test_a_completed_run_with_no_verdict_yet_is_not_post_oracle(db: Session) -> None:
    _, _, session = _session(db)
    study = _study(db, session, GOOD_SPECS)
    study_run(db, study=study, status=RunStatus.COMPLETED)

    assert session_stage(db, session) == "pre-bundle"


def test_a_newer_unsettled_run_keeps_the_earlier_settled_one(db: Session) -> None:
    _, _, session = _session(db)
    study = _study(db, session)
    _settle_run(db, study_run(db, study=study))
    study_run(db, study=study, status=RunStatus.RUNNING)

    assert session_stage(db, session) == "post-oracle"


def test_a_settled_run_of_a_closed_study_does_not_carry_over(db: Session) -> None:
    _, _, session = _session(db)
    old = _study(db, session)
    _settle_run(db, study_run(db, study=old))
    old.closed_at = utcnow()
    db.commit()
    _study(db, session)

    assert session_stage(db, session) == "scoping"


def test_study_stage_takes_the_profile_it_is_given(db: Session) -> None:
    _, project, session = _session(db)
    study = _study(db, session, CORE_SPECS)

    assert study_stage(db, study, effective_profile(project)) == "scoping"
    assert study_stage(db, study, None) == "pre-bundle"


def test_build_turn_request_carries_the_stage_and_the_specs_block(db: Session) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model")
    _, _, session = _session(db)
    _study(db, session, GOOD_SPECS)

    request = turn_input_for(db, session)

    assert request.project is not None
    assert request.project.stage == "pre-bundle"
    assert request.project.specs_block is not None
    assert "question:" in request.project.specs_block
    assert "Settled:" in request.project.specs_block


async def test_a_study_session_walks_through_its_stages(db: Session) -> None:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model")
    _, _, session = _session(db)
    study = _study(db, session)
    exec_config = ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )
    results_tools = {"close_study"}

    async def next_turn(*, loaded: bool = True) -> tuple[str, set[str], str]:
        """Stage, visible tools and project instructions of the next turn."""
        request = turn_input_for(db, session, skills=["study"] if loaded else [])
        assert request.project is not None
        deps = bare_deps(
            project=request.project,
            exec=local_exec(exec_config),
            skills=set(request.skills),
        )
        names = await tool_names(deps)
        text = await instructions_text(deps)
        return str(request.project.stage), names, text

    stage, names, text = await next_turn()
    assert stage == "scoping"
    assert not {"submit_bundle", *results_tools} & names
    assert "at the scoping stage" in text
    assert TREE.render("study-specs", specs=turn_input_specs(db, session)) in text

    settle_all(db, study, GOOD_SPECS)
    stage, names, text = await next_turn()
    assert stage == "pre-bundle"
    assert "submit_bundle" in names
    assert not results_tools & names
    assert "at the pre-bundle stage" in text
    assert check_study(db, session).stage == "pre-bundle"

    run = study_run(db, study=study, status=RunStatus.RUNNING)
    stage, names, _ = await next_turn()
    assert stage == "pre-bundle"
    assert not results_tools & names

    _settle_run(db, run, "fail")
    stage, names, text = await next_turn()
    assert stage == "post-oracle"
    assert {"submit_bundle", *results_tools} <= names
    assert "at the post-oracle stage" in text
    assert check_study(db, session).stage == "post-oracle"

    stage, names, text = await next_turn(loaded=False)
    assert "close_study" not in names
    assert "study is at the" not in text
    assert "The study's specs" not in text


def turn_input_specs(db: Session, session: AgentSession) -> str:
    request = turn_input_for(db, session, skills=["study"])
    assert request.project is not None
    assert request.project.specs_block is not None
    return request.project.specs_block


def _turn_for(db: Session, workflow_url: str | None) -> TurnInput:
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "default-model")
    _, project, session = _session(db, workflow_url)
    if workflow_url is not None:
        # The landed clone's checkout and sha, so the turn carries the workflow.
        git_dir = project_dir(project) / ".git"
        git_dir.mkdir(parents=True)
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
        project.workflow_sha = "0" * 40
        db.commit()
    return turn_input_for(db, session)


async def _project_text(request: TurnInput) -> str:
    assert request.project is not None
    deps = bare_deps(project=request.project)
    return project_instructions(run_context(deps))


async def test_a_profiled_project_turn_carries_its_knowledge_model(db: Session) -> None:
    request = _turn_for(db, EUR_URL)

    assert request.knowledge is not None
    assert request.knowledge.model == "pypsa-eur"
    assert request.project is not None
    assert request.project.profiled
    assert request.project.workflow_model == "pypsa-eur"
    text = await _project_text(request)
    assert f"a checkout of {EUR_URL} (pypsa-eur)" in text
    assert "no profile" not in text


async def test_an_unprofiled_project_turn_has_no_knowledge_model(db: Session) -> None:
    request = _turn_for(db, FIXTURE_URL)

    assert request.knowledge is None
    assert request.policy is not None
    assert request.project is not None
    assert not request.project.profiled
    assert request.project.workflow_model == "workflow"
    text = await _project_text(request)
    assert TREE.render("unprofiled", model="workflow") in text


def test_a_project_without_a_workflow_takes_the_default_profile(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_input.settings, "default_workflow", "pypsa-eur")
    request = _turn_for(db, None)

    assert request.knowledge is not None
    assert request.knowledge.model == "pypsa-eur"
    assert request.project is not None
    assert request.project.workflow_model is None
    assert not request.project.profiled
