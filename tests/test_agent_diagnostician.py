"""The diagnostician subagent and its `diagnose_run` wrapper, via `turn_events`."""

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.diagnostician import Diagnosis
from pypsa_app.backend.agent.events import TurnEvent
from pypsa_app.backend.agent.loop import turn_deps, turn_events
from pypsa_app.backend.agent.subagents import REGISTRY, SALVAGE_PROMPT
from pypsa_app.backend.agent.tools import agent
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
    ProjectDirInfo,
)
from pypsa_app.backend.schemas.turn_events import ToolResultEvent
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import (
    AgentLiveRunResponse,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import DelegationEnd
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import ExecResult
from runner.percall.models import ExecConfig
from tests.helpers.agent import bare_deps, make_turn, of, tool_calls, tool_names
from tests.helpers.agent_services import stub_service

USER_ID = uuid.UUID("0000beef-0000-0000-0000-000000000000")
PROJECT_ID = uuid.UUID("dead0000-0000-0000-0000-000000000000")
SESSION_ID = uuid.UUID("5e550000-0000-0000-0000-000000000000")
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
CAUSE = "the solver time limit is too low"
FAILED_RUN = AgentRunStatusResponse(
    run_id=uuid.UUID(RUN_ID),
    status="FAILED",
    kind="study",
    cancelling=False,
    configfile="config/run.yaml",
    error="rule solve failed",
    failed_jobs=[
        RunJobFailure(
            snakemake_job_id=1,
            rule="solve",
            error_message="TimeLimit",
            traceback="tb",
        )
    ],
    dispatched_by_session=True,
)
IDLE = AgentLiveRunResponse(run_id=None, status=None, name=None, cancellable=False)


class RecordingExecutor:
    """Records every exec call with its job class and staged files."""

    shadows_app_dir = False

    def __init__(self) -> None:
        self.runs: list[tuple[list[str], str, dict[str, str]]] = []

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        **kw: Any,
    ) -> ExecResult:
        del cwd, timeout, output_cap
        self.runs.append((argv, kw.get("job", "tool"), dict(kw.get("stage") or {})))
        return ExecResult(
            stdout="Job stats: all fine",
            stderr="",
            exit_code=0,
            truncated=False,
            timed_out=False,
        )


def final_tool(info: AgentInfo, kind: str) -> str:
    """The output tool for `kind`: a union output registers one tool per member."""
    (name,) = [t.name for t in info.output_tools if t.name.endswith(kind)]
    return name


def seen_configfile(messages: list[ModelMessage]) -> str:
    """The `configfile` the child read from its get_run_status result."""
    for m in messages:
        for p in m.parts:
            if isinstance(p, ToolReturnPart) and p.tool_name == "get_run_status":
                return str(p.content["configfile"])
    msg = "the child never read get_run_status"
    raise AssertionError(msg)


class Script:
    """How the scripted child behaves."""

    child = "fix"  # fix | loop
    salvage = "answer"  # answer | text
    returned: Any = None  # what `diagnose_run` handed the parent


SCRIPT = Script()
STATUS_ARGS = json.dumps({"run_id": RUN_ID})


async def _model(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
    names = {t.name for t in info.function_tools}
    returns = sum(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)
    winding_down = any(
        isinstance(p, UserPromptPart) and p.content == SALVAGE_PROMPT
        for m in messages
        for p in m.parts
    )
    if winding_down:
        if SCRIPT.salvage == "text":
            yield "no idea"
        else:
            diagnosis = {
                "run_id": RUN_ID,
                "cause": "rule solve failed, cause not yet pinned down",
                "evidence": ["TimeLimit in the solve traceback"],
                "plain_summary": "The diagnosis was cut short.",
            }
            yield {
                0: DeltaToolCall(
                    name=final_tool(info, "Diagnosis"),
                    json_args=json.dumps(diagnosis),
                )
            }
    elif "dry_run" in names:
        if SCRIPT.child == "loop":
            yield {0: DeltaToolCall(name="get_run_status", json_args=STATUS_ARGS)}
        elif returns == 0:
            yield {0: DeltaToolCall(name="get_run_status", json_args=STATUS_ARGS)}
        elif returns == 1:
            args = {
                "configfile": seen_configfile(messages),
                "overrides": {"time_limit": 100},
            }
            yield {0: DeltaToolCall(name="dry_run", json_args=json.dumps(args))}
        else:
            diagnosis = {
                "run_id": RUN_ID,
                "cause": CAUSE,
                "evidence": [],
                "fix": {"key": "time_limit", "new_value": "100", "why": "w"},
                "dry_run_ok": True,
                "dry_run_tail": "all fine",
                "cause_class": "resource-kill",
                "plain_summary": "The solver ran out of time.",
            }
            yield {
                0: DeltaToolCall(
                    name=final_tool(info, "Diagnosis"),
                    json_args=json.dumps(diagnosis),
                )
            }
    elif returns == 0:
        yield {
            0: DeltaToolCall(
                name="diagnose_run", json_args=json.dumps({"run_id": RUN_ID})
            )
        }
    else:
        SCRIPT.returned = next(
            p.content
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart) and p.tool_name == "diagnose_run"
        )
        yield "diagnosed"


def _exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text("time_limit: 10\n")
    return root


@pytest.fixture(autouse=True)
def _rows(engine_db) -> None:
    """The user, project and session every request carries, so the child's
    service calls resolve the turn's access on a real row."""
    engine_db.add(
        User(
            id=USER_ID,
            username="diag-user",
            role=UserRole.MEMBER,
            status=UserStatus.ACTIVE,
        )
    )
    project = Project(id=PROJECT_ID, name="p")
    project.members.append(ProjectMember(user_id=USER_ID, role=ProjectRole.OWNER))
    engine_db.add(project)
    engine_db.add(AgentSession(id=SESSION_ID, user_id=USER_ID, project_id=PROJECT_ID))
    engine_db.commit()


def _request(workdir: Path) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="why did my run fail",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5", api_key="k", base_url="http://x/"
            )
        },
        exec=_exec_config(),
        project=ProjectDirInfo(
            project_id=str(PROJECT_ID),
            workflow_url="http://repo",
            workdir=str(workdir),
        ),
        # diagnose_run is the study skill's tool on dev.
        skills=["study"],
    )


def _serve_run(
    monkeypatch: pytest.MonkeyPatch, view: AgentRunStatusResponse = FAILED_RUN
) -> None:
    stub_service(monkeypatch, turn_actions, "session_run_view", returns=view)
    stub_service(monkeypatch, turn_actions, "session_live_run", returns=IDLE)


async def _events(turn: TurnInput, executor: RecordingExecutor) -> list[TurnEvent]:
    deps = turn_deps(turn, executor=executor, registry=BackendRegistry())
    return [e async for e in turn_events(turn, deps)]


@pytest.fixture(autouse=True)
def _reset() -> None:
    global SCRIPT
    SCRIPT = Script()


async def _run(
    workdir: Path, executor: RecordingExecutor, monkeypatch: pytest.MonkeyPatch
) -> list[TurnEvent]:
    _serve_run(monkeypatch)
    with agent.override(model=FunctionModel(stream_function=_model)):
        return await _events(_request(workdir), executor)


def _results(events: list[TurnEvent], name: str) -> list[ToolResultEvent]:
    """The results of every call to the tool `name`, matched by call id."""
    ids = {c.id for c in tool_calls(events) if c.name == name}
    return [r for r in of(events, ToolResultEvent) if r.id in ids]


def _ends(events: list[TurnEvent]) -> list[DelegationEnd]:
    return of(events, DelegationEnd)


async def test_parent_result_summary_carries_the_diagnosis(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (result,) = _results(events, "diagnose_run")
    assert CAUSE in result.summary
    assert "resource-kill" in result.summary
    (end,) = _ends(events)
    assert end.status == "succeeded"
    assert end.output is not None
    assert end.output["dry_run_ok"] is True
    assert "partial" not in SCRIPT.returned


async def test_child_get_run_status_result_carries_the_run(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (status,) = _results(events, "get_run_status")
    assert '"status": "FAILED"' in status.summary
    call = next(c for c in tool_calls(events) if c.id == status.id)
    assert call.agent == "diagnostician"


async def test_the_fix_is_a_staged_overlay_and_the_checkout_stays(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change the diagnostician validates never lands in the checkout: it
    is a config file staged for the dry run and read after the run's own."""
    executor = RecordingExecutor()
    await _run(workdir, executor, monkeypatch)

    ((argv, _job, staged),) = executor.runs
    ((overlay, content),) = staged.items()
    assert overlay.startswith(".pypsa-app/")
    assert content == "time_limit: 100\n"
    assert argv[4:] == ["--configfile", "config/run.yaml", overlay]
    assert (workdir / "config" / "config.yaml").read_text() == "time_limit: 10\n"
    assert not any(workdir.rglob("*.yaml.*"))  # noqa: ASYNC240 a test tmp dir


async def test_dry_run_is_a_dryrun_job_of_snakemake_n(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = RecordingExecutor()
    await _run(workdir, executor, monkeypatch)

    ((argv, job, _staged),) = executor.runs
    assert argv[:4] == ["pixi", "run", "snakemake", "-n"]
    assert argv[4:6] == ["--configfile", "config/run.yaml"]
    assert job == "dryrun"


async def test_child_events_are_tagged_under_the_diagnose_run_call(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    call = next(c for c in tool_calls(events) if c.name == "diagnose_run")
    child = [c for c in tool_calls(events) if c.agent == "diagnostician"]
    assert {c.name for c in child} == {"get_run_status", "dry_run"}
    assert all(c.parent_id == call.id for c in child)


async def test_a_child_cut_short_yields_a_partial_diagnosis(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.child = "loop"
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (end,) = _ends(events)
    assert end.status == "succeeded"
    limit = REGISTRY["diagnostician"].request_limit
    assert end.requests == limit + 1
    assert SCRIPT.returned["partial"] is True
    assert SCRIPT.returned["cause"]
    assert SCRIPT.returned["fix"] is None
    assert SCRIPT.returned["dry_run_ok"] is False


async def test_a_failed_salvage_yields_a_failed_delegation(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.child = "loop"
    SCRIPT.salvage = "text"
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (end,) = _ends(events)
    assert end.status == "failed"
    assert SCRIPT.returned["status"] == "failed"
    assert SCRIPT.returned["reason"]
    assert "partial" not in SCRIPT.returned


async def test_diagnose_run_refuses_a_live_run_without_delegating(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve_run(
        monkeypatch,
        AgentRunStatusResponse(
            run_id=uuid.UUID(RUN_ID),
            status="RUNNING",
            kind="study",
            cancelling=False,
            dispatched_by_session=True,
        ),
    )
    executor = RecordingExecutor()
    with agent.override(model=FunctionModel(stream_function=_model)):
        events = await _events(_request(workdir), executor)

    (result,) = _results(events, "diagnose_run")
    assert "still RUNNING" in result.summary
    assert not _ends(events)
    assert not executor.runs


async def test_delegation_end_carries_the_brief(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (end,) = _ends(events)
    assert end.input == {"brief": f"Diagnose run {RUN_ID}."}


@pytest.mark.parametrize("skills", [(), ("study",)])
@pytest.mark.parametrize(
    ("exec_on", "project_on", "workflow", "visible"),
    [
        (True, True, "http://repo", True),
        (False, True, "http://repo", False),
        (True, True, None, False),
        (True, False, None, False),
    ],
)
async def test_diagnose_run_gate(
    skills: tuple[str, ...],
    *,
    exec_on: bool,
    project_on: bool,
    workflow: str | None,
    visible: bool,
    tmp_path: Path,
) -> None:
    project = (
        ProjectDirInfo(project_id="p1", workflow_url=workflow, workdir=str(tmp_path))
        if project_on
        else None
    )
    deps = bare_deps(
        exec_config=_exec_config() if exec_on else None,
        project=project,
        skills=set(skills),
    )
    # Only the study skill brings the runs toolset.
    expected = visible and bool(skills)
    assert ("diagnose_run" in await tool_names(deps)) is expected


def test_the_packaged_tree_lists_exactly_the_diagnostician() -> None:
    assert [spec.name for spec in TREE.subagents()] == ["diagnostician"]
    assert set(REGISTRY) == {"diagnostician"}


def test_diagnosis_rejects_a_cause_class_outside_the_taxonomy() -> None:
    base = {"run_id": RUN_ID, "cause": "c", "plain_summary": "s"}

    assert Diagnosis(**base).cause_class is None
    assert Diagnosis(**base, cause_class="solver").cause_class == "solver"
    with pytest.raises(ValidationError):
        Diagnosis(**base, cause_class="cosmic-rays")
