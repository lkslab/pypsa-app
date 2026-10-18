"""The diagnostician subagent behind the generic `delegate` tool, via `turn_events`."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from agent_contract.schemas import (
    AppConfig,
    ExecConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.diagnostician import Diagnosis
from pypsa_app.backend.agent.loop import turn_events
from pypsa_app.backend.agent.subagents import REGISTRY, SALVAGE_PROMPT
from pypsa_app.backend.agent.tools import TurnDeps, agent
from runner.percall.executor import ExecResult
from runner.percall.policy import MountPolicy
from tests.helpers.agent import tool_description, tool_names

RUN_ID = "run-1"
RUN_URL = f"http://app:8000/api/v1/agent/runs/{RUN_ID}"
CAUSE = "the solver time limit is too low"
FAILED_RUN = {
    "run_id": RUN_ID,
    "status": "FAILED",
    "configfile": "config/run.yaml",
    "error": "rule solve failed",
    "failed_jobs": [{"rule": "solve", "exception": "TimeLimit", "traceback": "tb"}],
}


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


def _request(workdir: Path) -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="why did my run fail",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5", api_key="k", base_url="http://x/"
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=_exec_config(),
        project=ProjectDirInfo(
            project_id="p1", workflow_url="http://repo", workdir=str(workdir)
        ),
    )


@pytest.fixture(autouse=True)
def _reset() -> None:
    global SCRIPT
    SCRIPT = Script()


async def _run(
    workdir: Path, executor: RecordingExecutor
) -> list[tuple[str, dict[str, Any]]]:
    respx.get(RUN_URL).mock(return_value=httpx.Response(200, json=FAILED_RUN))
    respx.get(RUN_URL.rsplit("/runs", 1)[0] + "/workdir/live-run").mock(
        return_value=httpx.Response(
            200,
            json={"run_id": None, "status": None, "name": None, "cancellable": False},
        )
    )
    with agent.override(model=FunctionModel(stream_function=_model)):
        return [e async for e in turn_events(_request(workdir), executor=executor)]


def _results(events: list[tuple[str, dict[str, Any]]], name: str) -> list[dict]:
    return [d for n, d in events if n == "tool-result" and d["name"] == name]


@respx.mock
async def test_parent_result_summary_carries_the_diagnosis(workdir: Path) -> None:
    events = await _run(workdir, RecordingExecutor())

    (result,) = [d for d in _results(events, "delegate") if "agent" not in d]
    assert CAUSE in result["summary"]
    assert "resource-kill" in result["summary"]
    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "succeeded"
    assert end["partial"] is False
    assert end["output"]["dry_run_ok"] is True
    assert "partial" not in SCRIPT.returned


@respx.mock
async def test_child_get_run_status_result_carries_failed_jobs(workdir: Path) -> None:
    events = await _run(workdir, RecordingExecutor())

    (status,) = _results(events, "get_run_status")
    assert "failed_jobs" in status["summary"]
    assert status["agent"] == "diagnostician"


@respx.mock
async def test_edit_file_writes_through_the_executor(workdir: Path) -> None:
    executor = RecordingExecutor()
    await _run(workdir, executor)

    assert executor.writes == [("config/config.yaml", "time_limit: 100\n")]
    assert (workdir / "config" / "config.yaml").read_text() == "time_limit: 100\n"


@respx.mock
async def test_dry_run_is_a_dryrun_job_of_snakemake_n(workdir: Path) -> None:
    executor = RecordingExecutor()
    await _run(workdir, executor)

    ((argv, job),) = executor.runs
    assert argv[:4] == ["pixi", "run", "snakemake", "-n"]
    assert argv[4:] == ["--configfile", "config/run.yaml"]
    assert job == "dryrun"


@respx.mock
async def test_child_events_are_tagged_under_the_delegate_call(
    workdir: Path,
) -> None:
    events = await _run(workdir, RecordingExecutor())

    call = next(d for n, d in events if n == "tool-call" and d["name"] == "delegate")
    child = [
        d
        for n, d in events
        if n in {"tool-call", "tool-result"} and d.get("agent") == "diagnostician"
    ]
    assert {d["name"] for d in child} == {"get_run_status", "edit_file", "dry_run"}
    assert all(d["parent_id"] == call["id"] for d in child)


@respx.mock
async def test_a_child_cut_short_yields_a_partial_diagnosis(workdir: Path) -> None:
    SCRIPT.child = "loop"
    events = await _run(workdir, RecordingExecutor())

    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "succeeded"
    assert end["partial"] is True
    limit = REGISTRY["diagnostician"].request_limit
    assert end["usage"]["requests"] == limit + 1
    assert SCRIPT.returned["partial"] is True
    assert SCRIPT.returned["cause"]
    assert SCRIPT.returned["fix"] is None
    assert SCRIPT.returned["dry_run_ok"] is False


@respx.mock
async def test_a_failed_salvage_yields_a_failed_delegation(workdir: Path) -> None:
    SCRIPT.child = "loop"
    SCRIPT.salvage = "text"
    events = await _run(workdir, RecordingExecutor())

    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "failed"
    assert SCRIPT.returned["status"] == "failed"
    assert SCRIPT.returned["reason"]
    assert "partial" not in SCRIPT.returned


@respx.mock
async def test_a_live_run_yields_not_diagnosable_from_the_child(
    workdir: Path,
) -> None:
    SCRIPT.live = True
    respx.get(RUN_URL).mock(
        return_value=httpx.Response(200, json={"run_id": RUN_ID, "status": "RUNNING"})
    )
    executor = RecordingExecutor()
    with agent.override(model=FunctionModel(stream_function=_model)):
        events = [e async for e in turn_events(_request(workdir), executor=executor)]

    (end,) = [d for n, d in events if n == "delegation-end"]
    assert end["status"] == "succeeded"
    assert end["output"]["outcome"] == "not_diagnosable"
    assert end["output"]["status"] == "RUNNING"
    assert SCRIPT.returned["outcome"] == "not_diagnosable"


@respx.mock
async def test_an_unknown_agent_errors_without_delegating(workdir: Path) -> None:
    SCRIPT.agent = "nobody"
    events = await _run(workdir, RecordingExecutor())

    (result,) = [d for d in _results(events, "delegate") if "agent" not in d]
    assert "unknown agent nobody" in result["summary"]
    assert "diagnostician" in result["summary"]
    assert not [n for n, _ in events if n == "delegation-start"]


@respx.mock
async def test_delegation_start_carries_the_brief(workdir: Path) -> None:
    events = await _run(workdir, RecordingExecutor())

    (start,) = [d for n, d in events if n == "delegation-start"]
    assert start["input"] == {"brief": BRIEF}


async def test_the_delegate_description_lists_the_catalog(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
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
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            exec_config=_exec_config() if exec_on else None,
            project=project,
        )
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
