"""The diagnostician: reads a failed run, inspects the checkout, fixes and dry-runs.

`diagnostician_agent.override(model=FunctionModel(...))` scripts the
inspection against a temp checkout and a recording executor, with the run
status back-channel stubbed by respx.
"""

import asyncio
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.diagnostician import (
    Diagnosis,
    DiagnosisFailure,
    diagnostician_agent,
    run_diagnostician,
)
from agent.executor import ExecResult
from agent.nested_agents import SUBAGENTS
from agent.schemas import ExecConfig, ProjectDirInfo

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
RUNS_URL = f"http://app:8000/api/v1/agent/runs/{RUN_ID}"
LOG_TAIL = "Error in rule build_demand:\n    KeyError: 'load_scale'\n"


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def write_text(self, path: str, content: str, cwd: Path) -> None:
        target = cwd / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def run(self, argv, cwd, timeout, output_cap, *, job="tool", stage=None):  # noqa: ASYNC109 matches the Executor protocol
        self.calls.append({"argv": argv, "cwd": cwd, "job": job})
        return ExecResult(
            stdout="Nothing to be done.",
            stderr="",
            exit_code=0,
            truncated=False,
            timed_out=False,
        )


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    root = tmp_path / "projects" / PROJECT_ID
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text("load:\n  scale: 1.0\n")
    return root


@pytest.fixture
async def deps(workdir: Path):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            exec_config=ExecConfig(
                python="python3",
                timeout=30,
                output_cap=4096,
                default_repo_url="x",
                dryrun_timeout=300,
                report_run_timeout=600,
            ),
            project=ProjectDirInfo(
                project_id=PROJECT_ID, workdir=str(workdir), stage="post-oracle"
            ),
            executor=RecordingExecutor(),
            events=asyncio.Queue(),
        )


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _call(name: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args)])


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


@respx.mock
async def test_reads_the_run_inspects_fixes_and_dry_runs(
    deps: TurnDeps, workdir: Path
) -> None:
    respx.get(RUNS_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "run_id": RUN_ID,
                "status": "FAILED",
                "kind": "bundle",
                "exit_code": 1,
                "log_tail": LOG_TAIL,
            },
        )
    )
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_run_status")
        if calls["n"] == 2:
            seen["status"] = _last_part(
                messages, "get_run_status", ToolReturnPart
            ).content
            return _call("read_file", path="config/config.yaml")
        if calls["n"] == 3:
            seen["config"] = _last_part(messages, "read_file", ToolReturnPart).content
            return _call(
                "edit_file",
                path="config/config.yaml",
                old_string="scale: 1.0",
                new_string="scale: 1.2",
            )
        if calls["n"] == 4:
            return _call("dry_run", configfile="config/config.yaml")
        seen["dry"] = _last_part(messages, "dry_run", ToolReturnPart).content
        return _final(
            info,
            "Diagnosis",
            {
                "run_id": RUN_ID,
                "cause": "build_demand: KeyError 'load_scale'",
                "evidence": ["KeyError: 'load_scale'"],
                "fix": {
                    "file": "config/config.yaml",
                    "key": "load.scale",
                    "old_value": "1.0",
                    "new_value": "1.2",
                    "why": "the load carrier card scales demand under load.scale",
                },
                "dry_run_ok": True,
                "dry_run_tail": "Nothing to be done.",
                "plain_summary": "The demand step could not find its scaling.",
            },
        )

    with diagnostician_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_diagnostician(
            deps, run_id=RUN_ID, usage=RunUsage(), parent_id="diag-1"
        )

    assert isinstance(outcome, Diagnosis)
    assert outcome.fix is not None
    assert outcome.fix.key == "load.scale"
    assert seen["status"]["log_tail"] == LOG_TAIL
    assert "scale: 1.0" in seen["config"]
    assert (workdir / "config" / "config.yaml").read_text() == "load:\n  scale: 1.2\n"
    assert seen["dry"]["exit_code"] == 0
    executor = deps.executor
    assert isinstance(executor, RecordingExecutor)
    assert executor.calls[0]["argv"][:4] == ["pixi", "run", "snakemake", "-n"]
    assert executor.calls[0]["job"] == "dryrun"
    events = _drain(deps)
    assert [d["name"] for n, d in events if n == "tool-call"] == [
        "get_run_status",
        "read_file",
        "edit_file",
        "dry_run",
    ]
    assert all(
        d["agent"] == "diagnostician" and d["parent_id"] == "diag-1" for _, d in events
    )


@respx.mock
async def test_a_workflow_run_from_the_shell_is_refused(deps: TurnDeps) -> None:
    """run_shell keeps the foreground-snakemake refusal; dry_run is the way."""
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("run_shell", command="snakemake --cores 4 all")
        seen["shell"] = _last_part(messages, "run_shell", ToolReturnPart).content
        return _final(info, "DiagnosisFailure", {"error": "gave up"})

    with diagnostician_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_diagnostician(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, DiagnosisFailure)
    assert "Refusing" in seen["shell"]["error"]
    assert deps.executor.calls == []  # type: ignore[attr-defined]


async def test_a_run_that_never_diagnoses_is_a_failure(deps: TurnDeps) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _call("read_file", path="config/config.yaml")

    with diagnostician_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_diagnostician(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, DiagnosisFailure)
    assert "request_limit" in outcome.error


def test_the_diagnostician_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["diagnostician"]

    assert spec.agent is diagnostician_agent
    assert spec.source == "src/agent/context/agents/diagnostician.md"
    assert "never dispatch" in spec.instructions
