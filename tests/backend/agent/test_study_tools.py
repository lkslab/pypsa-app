"""The study toolset: each impl over a real study row, and the close service."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend.agent import study_tools
from pypsa_app.backend.errors import ConflictError, ForbiddenError, UnprocessableError
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectRole,
    RunStatus,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import AgentBundleSubmitResponse
from pypsa_app.backend.services.agent.skills import close_study_for_run, record_loads
from pypsa_app.backend.services.study.lifecycle import open_study_of
from tests.support.agent import deps_for, local_exec, run_context, tool_names
from tests.support.agent_services import stub_service
from tests.support.knowledge import FIXTURE_TREE
from tests.support.networks import add_network
from tests.support.study import (
    GOOD_SPECS,
    add_backend,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
    study_run,
)
from tests.support.users import add_member, add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps

STUDY_TOOLS = {
    "settle_spec",
    "drop_spec",
    "write_bundle",
    "check_study",
    "submit_bundle",
    "close_study",
}
RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
SUCCESS = AgentBundleSubmitResponse(
    run_id=RUN_ID,
    name="bundle-o1",
    status=RunStatus.QUEUED,
    configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
    targets=["results/networks/base_s.nc"],
    monitor_id=MONITOR_ID,
)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "knowledge_dir": str(FIXTURE_TREE),
        "default_model": "alpha",
    }


@pytest.fixture
def env(
    app: FastAPI, db: Session, tmp_path: Path
) -> tuple[Session, User, Project, AgentSession, Study, TurnDeps]:
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id, skills=["study"])
    db.add(session)
    db.commit()
    study = study_for(db, session)
    deps = deps_for(
        db,
        user=user,
        project_row=project,
        session=session,
        project=ProjectDirInfo(
            project_id=str(project.id), workflow_url=None, workdir=project.path
        ),
        skills={"study"},
    )
    return db, user, project, session, study, deps


def _fails(body: dict[str, Any]) -> list[str]:
    return [f["code"] for f in body["findings"] if f["level"] == "fail"]


# --- settle_spec / drop_spec ----------------------------------------------------


async def test_settle_spec_returns_the_service_shape(env) -> None:
    db, _user, _project, _session, study, deps = env

    result = await study_tools.settle_spec(
        run_context(deps), "question", "How cheap?", "verbatim"
    )

    assert result["stage"] == "scoping"
    assert result["specs"] == {"question": {"value": "How cheap?", "why": "verbatim"}}
    assert result["verdict"]["checker"] == "specs"
    db.expire_all()
    assert set(study.specs) == {"question"}


async def test_settle_spec_refusal_is_an_error_result(env) -> None:
    db, *_rest, study, deps = env

    result = await study_tools.settle_spec(
        run_context(deps), "no_such_key", "x", "because"
    )

    assert "key-unknown" in result["error"]
    db.expire_all()
    assert study.specs == {}


async def test_settle_spec_takes_an_emissions_target_year_mapping(env) -> None:
    db, *_rest, study, deps = env

    result = await study_tools.settle_spec(
        run_context(deps),
        "emissions_target",
        {"2030": 0.45, "2050": 0.0},
        "agreed cap",
    )

    assert "error" not in result
    db.expire_all()
    assert "emissions_target" in study.specs


async def test_drop_spec_removes_a_key_and_refuses_an_unsettled_one(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study, {"question": GOOD_SPECS["question"]})

    dropped = await study_tools.drop_spec(run_context(deps), "question")
    again = await study_tools.drop_spec(run_context(deps), "question")

    assert dropped["specs"] == {}
    assert "not settled" in again["error"]


# --- write_bundle / check_study -------------------------------------------------


async def test_write_bundle_returns_the_verdict_shape(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study)

    result = await study_tools.write_bundle(
        run_context(deps), Bundle.model_validate(bundle_doc())
    )

    assert result["checker"] == "bundle"
    assert _fails(result) == []
    db.expire_all()
    assert study.bundle["model"] == "alpha"


async def test_write_bundle_returns_a_failing_verdict_not_an_error(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study)
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}

    result = await study_tools.write_bundle(
        run_context(deps), Bundle.model_validate(bundle_doc(justified_by=cited))
    )

    assert _fails(result) == ["citation-unresolvable"]


async def test_check_study_adds_the_fail_lines_of_both_verdicts(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study, {k: v for k, v in GOOD_SPECS.items() if k != "foresight"})
    study.bundle = bundle_doc(
        justified_by={"book": "generation_conversion", "card": "nope", "rung": "L1"}
    )
    db.commit()

    result = await study_tools.check_study(run_context(deps))

    assert result["stage"] == "scoping"
    assert result["passed"] is False
    assert any(line.startswith("[FAIL] key-missing:") for line in result["fix"])
    assert any(
        line.startswith("[FAIL] citation-unresolvable:") for line in result["fix"]
    )
    assert set(result) == {"stage", "specs", "bundle", "passed", "fix"}


async def test_check_study_of_a_clean_study_has_no_fix_lines(env) -> None:
    db, *_rest, study, deps = env
    settle_all(db, study)

    result = await study_tools.check_study(run_context(deps))

    assert (result["stage"], result["passed"], result["fix"]) == (
        "pre-bundle",
        True,
        [],
    )
    assert result["bundle"] is None


# --- submit_bundle --------------------------------------------------------------


async def test_submit_bundle_halts_the_turn_on_the_monitor(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    *_rest, session, _study, deps = env
    submit = stub_service(
        monkeypatch, turn_actions, "submit_session_bundle", returns=SUCCESS
    )

    result = await study_tools.submit_bundle(run_context(deps))

    assert submit.kwargs == {"backend": None, "require_review": False}
    assert submit.args[2].id == session.id
    assert result == SUCCESS.model_dump(mode="json")
    assert deps.halt == f"monitor {MONITOR_ID} armed on run bundle-o1"


async def test_submit_bundle_requires_review_when_exec_is_on(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    *_rest, deps = env
    deps.exec = local_exec()
    submit = stub_service(
        monkeypatch, turn_actions, "submit_session_bundle", returns=SUCCESS
    )

    await study_tools.submit_bundle(run_context(deps))

    assert submit.kwargs == {"backend": None, "require_review": True}


async def test_submit_bundle_refusal_is_an_error_result_and_does_not_halt(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    *_rest, deps = env
    stub_service(
        monkeypatch,
        turn_actions,
        "submit_session_bundle",
        raises=UnprocessableError("[FAIL] key-missing: 'foresight' is not settled"),
    )

    result = await study_tools.submit_bundle(run_context(deps))

    assert result == {"error": "[FAIL] key-missing: 'foresight' is not settled"}
    assert deps.halt is None


async def test_submit_bundle_over_a_real_gate_failure_is_the_fail_lines(env) -> None:
    db, *_rest, deps = env
    add_backend(db)

    result = await study_tools.submit_bundle(run_context(deps))

    assert "bundle-missing" in result["error"]
    assert deps.halt is None


# --- close_study ----------------------------------------------------------------


def _solved_run(
    db: Session, project: Project, study: Study, *, verdict: str | None = "pass"
) -> tuple[Any, str]:
    network = add_network(project)
    run = study_run(db, study=study, verify=[("solved", network)])
    row = db.get(StudyRun, run.id)
    row.verdict = verdict
    db.commit()
    return run, network


async def test_close_study_closes_the_study_and_strips_the_skill(env) -> None:
    db, _user, project, session, study, deps = env
    run, _network = _solved_run(db, project, study)

    result = await study_tools.close_study(run_context(deps), str(run.id))

    assert result == {"closed": True, "run_id": str(run.id)}
    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []
    assert study.closed_at is not None
    assert study.result_run_id == run.id
    assert open_study_of(db, session.id) is None


async def test_close_study_refuses_a_run_of_another_study(env) -> None:
    db, _user, project, session, study, deps = env
    other = study_for(db, session)
    study.closed_at = utcnow()
    db.commit()
    run, _ = _solved_run(db, project, study)

    result = await study_tools.close_study(run_context(deps), str(run.id))

    assert result == {"error": "run does not belong to this study"}
    assert open_study_of(db, session.id).id == other.id


@pytest.mark.parametrize("verdict", ["fail", "transient", "infra-error"])
async def test_close_study_refuses_a_non_pass_verdict(env, verdict: str) -> None:
    db, _user, project, _session, study, deps = env
    run, _ = _solved_run(db, project, study, verdict=verdict)

    result = await study_tools.close_study(run_context(deps), str(run.id))

    assert verdict in result["error"]
    db.expire_all()
    assert study.closed_at is None


async def test_close_study_refuses_an_unsettled_run(env) -> None:
    db, _user, project, _session, study, deps = env
    run, _ = _solved_run(db, project, study, verdict=None)

    result = await study_tools.close_study(run_context(deps), str(run.id))

    assert result == {"error": "the run is not settled"}


async def test_close_study_refuses_a_missing_solved_record(env) -> None:
    db, _user, _project, _session, study, deps = env
    run = study_run(db, study=study, verify=[("solved", "networks/missing.record")])
    db.get(StudyRun, run.id).verdict = "pass"
    db.commit()

    result = await study_tools.close_study(run_context(deps), str(run.id))

    assert result == {"error": "the run's solved verify network is not a ready record"}
    db.expire_all()
    assert study.closed_at is None


async def test_close_study_refuses_a_run_with_no_solved_verify_entry(env) -> None:
    db, _user, project, _session, study, deps = env
    run = study_run(db, study=study, verify=[("prepared", add_network(project))])
    db.get(StudyRun, run.id).verdict = "pass"
    db.commit()

    result = await study_tools.close_study(run_context(deps), str(run.id))

    assert "not a ready record" in result["error"]


async def test_close_study_with_a_bad_run_id_is_an_error_result(env) -> None:
    *_rest, deps = env

    result = await study_tools.close_study(run_context(deps), "not-a-uuid")

    assert "run_id" in result["error"]


# --- close_study_for_run, the service --------------------------------------------


def _service_env(env) -> tuple[Session, User, Project, AgentSession, Study]:
    db, user, project, session, study, _deps = env
    return db, user, project, session, study


def test_close_study_for_run_needs_an_editor(env) -> None:
    db, _user, project, session, study = _service_env(env)
    run, _ = _solved_run(db, project, study)
    viewer = add_user(db)
    add_member(db, project, viewer)

    with pytest.raises(ForbiddenError):
        close_study_for_run(
            db, editor_access(project, viewer, ProjectRole.VIEWER), session, run.id
        )

    assert open_study_of(db, session.id) is not None


def test_close_study_for_run_of_a_run_in_another_project_is_422(env) -> None:
    db, user, project, session, _study = _service_env(env)
    other = add_project(db, user, name="other")
    other_session = AgentSession(user_id=user.id, project_id=other.id)
    db.add(other_session)
    db.commit()
    foreign, _ = _solved_run(db, other, study_for(db, other_session))

    for run_id in (foreign.id, uuid.uuid4()):
        with pytest.raises(UnprocessableError, match="does not belong to this study"):
            close_study_for_run(db, editor_access(project, user), session, run_id)


def test_close_study_for_run_refuses_a_network_of_another_project(env) -> None:
    db, user, project, session, study = _service_env(env)
    other = add_project(db, user, name="other")
    foreign = add_network(other)
    run = study_run(db, study=study, verify=[("solved", foreign)])
    db.get(StudyRun, run.id).verdict = "pass"
    db.commit()

    with pytest.raises(ConflictError, match="not a ready record"):
        close_study_for_run(db, editor_access(project, user), session, run.id)


def test_close_study_for_run_closes_on_a_ready_solved_network(env) -> None:
    db, user, project, session, study = _service_env(env)
    run, _ = _solved_run(db, project, study)

    close_study_for_run(db, editor_access(project, user), session, run.id)

    db.expire_all()
    assert study.closed_at is not None
    assert study.result_run_id == run.id
    assert db.get(AgentSession, session.id).skills == []


def test_a_turn_that_loaded_study_before_a_close_persists_without_it(env) -> None:
    db, user, project, session, study = _service_env(env)
    session.skills = []
    db.commit()
    run, _ = _solved_run(db, project, study)
    started = utcnow() - timedelta(seconds=5)
    parts = [
        {
            "type": "tool-call",
            "name": "load_skill",
            "args": {"skill": "study"},
            "summary": "{}",
        }
    ]

    close_study_for_run(db, editor_access(project, user), session, run.id)
    record_loads(db, session.id, parts, started)
    db.commit()

    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []
    # A later turn loading it again is not blocked by the earlier close.
    record_loads(db, session.id, parts, utcnow() + timedelta(seconds=5))
    db.commit()
    assert db.get(AgentSession, session.id).skills == ["study"]
    assert open_study_of(db, session.id).id != study.id


# --- visibility -----------------------------------------------------------------


async def test_the_edit_tools_show_with_the_study_skill_and_hide_without(env) -> None:
    *_rest, deps = env
    edit_tools = {"settle_spec", "drop_spec", "write_bundle", "check_study"}

    assert edit_tools <= await tool_names(deps)
    deps.skills = set()
    names = await tool_names(deps)

    assert not names & STUDY_TOOLS
    assert {"list_networks", "save_report"} <= names


@pytest.mark.parametrize(
    ("stage", "submit", "close"),
    [
        ("scoping", False, False),
        ("pre-bundle", True, False),
        ("post-oracle", True, True),
    ],
)
async def test_submit_and_close_follow_the_stage(
    env, stage: str, *, submit: bool, close: bool
) -> None:
    *_rest, deps = env
    deps.exec = local_exec()
    deps.project = deps.project.model_copy(update={"stage": stage})

    names = await tool_names(deps)

    assert ("submit_bundle" in names) is submit
    assert ("close_study" in names) is close


async def test_a_halted_turn_hides_every_study_tool(env) -> None:
    *_rest, deps = env
    deps.halt = f"monitor {MONITOR_ID} armed on run bundle-o1"

    assert await tool_names(deps) == set()
