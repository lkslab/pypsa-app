"""The consultant's post-oracle dispatches: visibility and what they hand back."""

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.diagnostician import diagnostician_agent
from agent.results_analyst import results_agent
from agent.run_tools import analyse_results, diagnose_run
from agent.schemas import ExecConfig, ProjectDirInfo
from tests.helpers.agent import tool_names

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
DISPATCHES = {"diagnose_run", "analyse_results"}


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            # The study skill in effect: the diagnostician is the study's.
            skills=frozenset({"study"}),
            exec_config=ExecConfig(
                python="python3",
                timeout=30,
                output_cap=4096,
                default_repo_url="x",
                dryrun_timeout=300,
                report_run_timeout=600,
            ),
            project=ProjectDirInfo(
                project_id=PROJECT_ID,
                workdir=f"/nonexistent/projects/{PROJECT_ID}",
                stage="post-oracle",
            ),
        )


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


class _Ctx:
    def __init__(self, deps: TurnDeps) -> None:
        self.deps = deps
        self.usage = RunUsage()
        self.tool_call_id = "outer-1"


# --- visibility -----------------------------------------------------------------


async def test_dispatches_show_at_post_oracle(deps: TurnDeps) -> None:
    assert DISPATCHES <= await tool_names(deps)


@pytest.mark.parametrize("stage", ["scoping", "pre-bundle"])
async def test_dispatches_hidden_before_post_oracle(deps: TurnDeps, stage: str) -> None:
    assert deps.project is not None
    deps.project.stage = stage  # type: ignore[assignment]

    assert (await tool_names(deps)).isdisjoint(DISPATCHES)


async def test_only_the_diagnosis_needs_an_exec_config(deps: TurnDeps) -> None:
    deps.exec_config = None

    names = await tool_names(deps)

    assert "analyse_results" in names
    assert "diagnose_run" not in names


async def test_dispatches_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    assert (await tool_names(deps)).isdisjoint(DISPATCHES)


# --- what the consultant gets back ----------------------------------------------


async def test_diagnose_run_returns_the_diagnosis_as_a_dict(deps: TurnDeps) -> None:
    deps.model = object()  # type: ignore[assignment]

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info,
            "Diagnosis",
            {
                "run_id": "r1",
                "cause": "solver crashed",
                "fix": None,
                "plain_summary": "The solver ran out of memory.",
            },
        )

    with diagnostician_agent.override(model=FunctionModel(model_fn)):
        result = await diagnose_run(_Ctx(deps), "r1")

    assert result["cause"] == "solver crashed"
    assert result["fix"] is None
    assert result["dry_run_ok"] is False


async def test_analyse_results_returns_the_brief_as_a_dict(deps: TurnDeps) -> None:
    deps.model = object()  # type: ignore[assignment]

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info,
            "ResultsBrief",
            {
                "run_id": "r1",
                "primary_scenario": "study",
                "plain_summary": "Nothing rendered.",
                "gaps": ["all"],
            },
        )

    with results_agent.override(model=FunctionModel(model_fn)):
        result = await analyse_results(_Ctx(deps), "r1")

    assert result["run_id"] == "r1"
    assert result["figures"] == []
    assert result["gaps"] == ["all"]


async def test_dispatches_refuse_without_a_model(deps: TurnDeps) -> None:
    assert deps.model is None

    diagnosed = await diagnose_run(_Ctx(deps), "r1")
    analysed = await analyse_results(_Ctx(deps), "r1")

    assert "No model" in diagnosed["error"]
    assert "No model" in analysed["error"]
