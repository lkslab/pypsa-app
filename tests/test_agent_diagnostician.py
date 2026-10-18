"""The diagnostician subagent behind the generic `delegate` tool, via `turn_events`."""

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
from pypsa_app.backend.schemas.agent import (
    AgentLiveRunResponse,
    AgentRunStatusResponse,
)
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.envstore import EnvRef
from runner.percall.executor import ExecResult
from runner.percall.models import ExecConfig
from runner.percall.policy import MountPolicy
from tests.helpers.agent import bare_deps, make_turn, tool_description, tool_names
from tests.helpers.agent_services import stub_service

USER_ID = uuid.UUID("0000beef-0000-0000-0000-000000000000")
PROJECT_ID = uuid.UUID("dead0000-0000-0000-0000-000000000000")
SESSION_ID = uuid.UUID("5e550000-0000-0000-0000-000000000000")
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
CAUSE = "the solver time limit is too low"
FAILED_RUN = AgentRunStatusResponse(
    run_id=uuid.UUID(RUN_ID),
    status="FAILED",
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
    """Records every exec and writes files to disk, like the local backing."""

    def __init__(self) -> None:
        self.runs: list[tuple[list[str], str]] = []
        self.writes: list[tuple[str, str]] = []

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        **kw: Any,
    ) -> ExecResult:
        del cwd, timeout, output_cap
        self.runs.append((argv, kw.get("job", "tool")))
        return ExecResult(
            stdout="Job stats: all fine",
            stderr="",
            exit_code=0,
            truncated=False,
            timed_out=False,
        )

    async def write_text(
        self, path: str, content: str, cwd: Path, *, policy: MountPolicy = MountPolicy()
    ) -> None:
        self.writes.append((path, content))
        (cwd / path).write_text(content, encoding="utf-8")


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
    live = False  # the child finds a live run
    agent = "diagnostician"  # what the parent hands `delegate`
    salvage = "answer"  # answer | text
    returned: Any = None  # what `delegate` handed the parent


SCRIPT = Script()
STATUS_ARGS = json.dumps({"run_id": RUN_ID})
BRIEF = f"Diagnose run {RUN_ID}, it failed in the solve rule."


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
        elif SCRIPT.live:
            outcome = {
                "outcome": "not_diagnosable",
                "run_id": RUN_ID,
                "status": "RUNNING",
                "reason": "the run has not finished",
            }
            yield {
                0: DeltaToolCall(
                    name=final_tool(info, "NotDiagnosable"),
                    json_args=json.dumps(outcome),
                )
            }
        elif returns == 1:
            args = {
                "path": "config/config.yaml",
                "old_string": "time_limit: 10",
                "new_string": "time_limit: 100",
            }
            yield {0: DeltaToolCall(name="edit_file", json_args=json.dumps(args))}
        elif returns == 2:
            args = {"configfile": seen_configfile(messages)}
            yield {0: DeltaToolCall(name="dry_run", json_args=json.dumps(args))}
        else:
            diagnosis = {
                "run_id": RUN_ID,
                "cause": CAUSE,
                "evidence": [],
                "fix": {"file": "c.yaml", "key": "t", "new_value": "1", "why": "w"},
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
                name="delegate",
                json_args=json.dumps({"agent": SCRIPT.agent, "brief": BRIEF}),
            )
        }
    else:
        SCRIPT.returned = next(
            p.content
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart) and p.tool_name == "delegate"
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
    )


def _serve_run(
    monkeypatch: pytest.MonkeyPatch, view: AgentRunStatusResponse = FAILED_RUN
) -> None:
    stub_service(monkeypatch, turn_actions, "session_run_view", returns=view)
    stub_service(monkeypatch, turn_actions, "session_live_run", returns=IDLE)


class _FakeEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:
        return EnvRef(hash="abc", manifest_path="/store/envs/abc/pixi.toml")


async def _events(turn: TurnInput, executor: RecordingExecutor) -> list:
    deps = turn_deps(
        turn, executor=executor, registry=BackendRegistry(), envs=_FakeEnvs()
    )
    return [e async for e in turn_events(turn, deps)]


@pytest.fixture(autouse=True)
def _reset() -> None:
    global SCRIPT
    SCRIPT = Script()


async def _run(
    workdir: Path, executor: RecordingExecutor, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, dict[str, Any]]]:
    _serve_run(monkeypatch)
    with agent.override(model=FunctionModel(stream_function=_model)):
        return await _events(_request(workdir), executor)


def _results(events: list[tuple[str, dict[str, Any]]], name: str) -> list[dict]:
    return [d for n, d in events if n == "tool-result" and d["name"] == name]


async def test_parent_result_summary_carries_the_diagnosis(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (result,) = [d for d in _results(events, "delegate") if "agent" not in d]
    assert CAUSE in result["summary"]
    assert "resource-kill" in result["summary"]
    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "succeeded"
    assert end["partial"] is False
    assert end["output"]["dry_run_ok"] is True
    assert "partial" not in SCRIPT.returned


async def test_child_get_run_status_result_carries_the_run(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (status,) = _results(events, "get_run_status")
    assert '"status": "FAILED"' in status["summary"]
    assert status["agent"] == "diagnostician"


async def test_edit_file_writes_through_the_executor(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = RecordingExecutor()
    await _run(workdir, executor, monkeypatch)

    assert executor.writes == [("config/config.yaml", "time_limit: 100\n")]
    assert (workdir / "config" / "config.yaml").read_text() == "time_limit: 100\n"


async def test_dry_run_is_a_dryrun_job_of_snakemake_n(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = RecordingExecutor()
    await _run(workdir, executor, monkeypatch)

    ((argv, job),) = executor.runs
    assert argv[:5] == [
        "pixi",
        "run",
        "--manifest-path",
        "/store/envs/abc/pixi.toml",
        "--no-install",
    ]
    assert argv[5:8] == ["snakemake", "-n", "--configfile"]
    assert argv[8:] == ["config/run.yaml"]
    assert job == "dryrun"


async def test_child_events_are_tagged_under_the_delegate_call(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    call = next(d for n, d in events if n == "tool-call" and d["name"] == "delegate")
    child = [
        d
        for n, d in events
        if n in {"tool-call", "tool-result"} and d.get("agent") == "diagnostician"
    ]
    assert {d["name"] for d in child} == {"get_run_status", "edit_file", "dry_run"}
    assert all(d["parent_id"] == call["id"] for d in child)


async def test_a_child_cut_short_yields_a_partial_diagnosis(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.child = "loop"
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "succeeded"
    assert end["partial"] is True
    limit = REGISTRY["diagnostician"].request_limit
    assert end["usage"]["requests"] == limit + 1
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

    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "failed"
    assert SCRIPT.returned["status"] == "failed"
    assert SCRIPT.returned["reason"]
    assert "partial" not in SCRIPT.returned


async def test_a_live_run_yields_not_diagnosable_from_the_child(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.live = True
    _serve_run(
        monkeypatch,
        AgentRunStatusResponse(
            run_id=uuid.UUID(RUN_ID),
            status="RUNNING",
            cancelling=False,
            dispatched_by_session=True,
        ),
    )
    executor = RecordingExecutor()
    with agent.override(model=FunctionModel(stream_function=_model)):
        events = await _events(_request(workdir), executor)

    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "succeeded"
    assert end["output"]["outcome"] == "not_diagnosable"
    assert end["output"]["status"] == "RUNNING"
    assert SCRIPT.returned["outcome"] == "not_diagnosable"


async def test_an_unknown_agent_errors_without_delegating(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.agent = "nobody"
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (result,) = [d for d in _results(events, "delegate") if "agent" not in d]
    assert "unknown agent nobody" in result["summary"]
    assert "diagnostician" in result["summary"]
    assert not [n for n, _ in events if n == "delegation-start"]


async def test_delegation_start_carries_the_brief(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = await _run(workdir, RecordingExecutor(), monkeypatch)

    (start,) = [d for n, d in events if n == "delegation-start"]
    assert start["input"] == {"brief": BRIEF}


async def test_the_delegate_description_lists_the_catalog(tmp_path: Path) -> None:
    deps = bare_deps(
        exec_config=_exec_config(),
        project=ProjectDirInfo(
            project_id="p1", workflow_url="http://repo", workdir=str(tmp_path)
        ),
    )
    description = await tool_description(deps, "delegate")
    assert f"- diagnostician: {REGISTRY['diagnostician'].description}" in description


@pytest.mark.parametrize(
    ("exec_on", "project_on", "workflow", "visible"),
    [
        (True, True, "http://repo", True),
        (False, True, "http://repo", False),
        (True, True, None, True),
        (True, False, None, False),
    ],
)
async def test_delegate_gate(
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
    deps = bare_deps(exec_config=_exec_config() if exec_on else None, project=project)
    assert ("delegate" in await tool_names(deps)) is visible


def test_the_packaged_tree_lists_exactly_the_diagnostician() -> None:
    assert [spec.name for spec in TREE.subagents()] == ["diagnostician"]
    assert set(REGISTRY) == {"diagnostician"}


def test_diagnosis_rejects_a_cause_class_outside_the_taxonomy() -> None:
    base = {"run_id": RUN_ID, "cause": "c", "plain_summary": "s"}

    assert Diagnosis(**base).cause_class is None
    assert Diagnosis(**base, cause_class="solver").cause_class == "solver"
    with pytest.raises(ValidationError):
        Diagnosis(**base, cause_class="cosmic-rays")
