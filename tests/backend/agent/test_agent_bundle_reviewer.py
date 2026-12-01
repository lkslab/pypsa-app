"""The bundle reviewer: its brief, its toolset and its dry run."""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai import RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage
from sqlalchemy import select

from pypsa_app.backend.agent import bundle_reviewer, subagents
from pypsa_app.backend.agent.bundle_reviewer import BUNDLE_REVIEWER
from pypsa_app.backend.agent.subagents import (
    BriefRefused,
    SubagentDeps,
    toolset_tool_names,
)
from pypsa_app.backend.models import AgentSession, User
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.study.review import bundle_hash
from pypsa_app.backend.workdir.paths import study_review_configfile
from runner.calls.runtime import CallSurface  # noqa: F401
from tests.support.agent import deps_for, local_exec, run_context
from tests.support.fakes.envs import FakeEnvs
from tests.support.fakes.executor import RecordingExecutor
from tests.support.knowledge import FIXTURE_TREE
from tests.support.study import (
    GOOD_SPECS,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {
        "mode": "server",
        "knowledge_dir": str(FIXTURE_TREE),
        "default_workflow": "alpha",
    }


@pytest.fixture
def env(app, db: "Session", tmp_path: Path):
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id, skills=["study"])
    db.add(session)
    db.commit()
    study = study_for(db, session)
    executor = RecordingExecutor()
    deps = deps_for(
        db,
        user=user,
        project_row=project,
        session=session,
        project=ProjectDirInfo(
            project_id=str(project.id), workflow_url=None, workdir=project.path
        ),
        skills={"study"},
        exec=local_exec(executor=executor, envs=FakeEnvs()),
    )
    return db, project, session, study, deps, executor


def _child_ctx(deps: Any) -> RunContext[SubagentDeps]:
    return RunContext(deps=SubagentDeps(turn=deps), model=TestModel(), usage=RunUsage())


async def test_the_brief_carries_specs_bundle_verdict_and_cited_ids(env) -> None:
    db, _project, _session, study, deps, _executor = env
    settle_all(db, study)
    study.bundle = bundle_doc()
    db.commit()

    brief = await BUNDLE_REVIEWER.brief(run_context(deps), "check the wind change")

    text = brief.text
    assert GOOD_SPECS["question"]["value"] in text
    assert "air-source-heat-pump" in text
    assert json.dumps(study.bundle["changes"][0]["key"]) in text
    assert "check_study verdict" in text
    assert "topic_card: heat-decarbonisation" in text
    assert "generation_conversion/wind" in text
    order = [
        text.index(m)
        for m in (
            "Question and settled specs",
            "## Bundle",
            "check_study verdict",
            "Cited ids",
            "Primary's note:",
        )
    ]
    assert order == sorted(order)
    assert text.endswith("check the wind change")


async def test_the_brief_hashes_the_bundle_the_reviewer_saw(env) -> None:
    db, _project, _session, study, deps, _executor = env
    study.bundle = bundle_doc()
    db.commit()

    brief = await BUNDLE_REVIEWER.brief(run_context(deps), "")

    assert brief.review_target is not None
    assert brief.review_target.study_id == study.id
    assert brief.review_target.bundle_hash == bundle_hash(study.bundle)


async def test_no_study_or_no_bundle_refuses_the_brief(env) -> None:
    _db, _project, _session, study, deps, _executor = env
    assert study.bundle is None

    with pytest.raises(BriefRefused):
        await BUNDLE_REVIEWER.brief(run_context(deps), "")


def test_the_toolset_holds_no_delegating_or_user_facing_tool() -> None:
    held: set[str] = set()
    for toolset in BUNDLE_REVIEWER.agent.toolsets:
        held |= toolset_tool_names(toolset)

    assert {
        "read_file",
        "run_shell",
        "dry_run",
        "get_topic_card",
        "get_carrier",
        "get_method",
    } <= held
    assert not held & {
        "delegate",
        "ask",
        "edit_file",
        "write_bundle",
        "submit_bundle",
    }
    assert "delegate" in subagents.DELEGATING_TOOL_NAMES


async def test_the_dry_run_folds_the_bundle_to_the_review_path(env) -> None:
    db, project, session, study, deps, executor = env
    settle_all(db, study)
    study.bundle = bundle_doc()
    db.commit()

    await bundle_reviewer.dry_run(_child_ctx(deps))

    [call] = executor.calls
    configfile = study_review_configfile(session.id)
    assert call.argv[5:8] == ["snakemake", "-n", "--configfile"]
    assert call.argv[8] == configfile
    assert (Path(project.path) / configfile).is_file()
    assert call.job == "dryrun"


async def test_a_failing_gate_returns_its_fail_lines_and_runs_nothing(env) -> None:
    _db, _project, _session, _study, deps, executor = env

    result = await bundle_reviewer.dry_run(_child_ctx(deps))

    assert "bundle-missing" in json.dumps(result)
    assert executor.calls == []
