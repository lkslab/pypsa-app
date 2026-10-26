"""The consultant's research dispatches: visibility and what they hand back."""

from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.policy_researcher import policy_agent
from pypsa_app.backend.agent.scope_tools import research_policy, scope_question
from pypsa_app.backend.agent.scoper import ScopingBrief, scoper_agent
from pypsa_app.backend.schemas.turn import KnowledgeConfig, ProjectDirInfo
from tests.helpers.agent import bare_deps, tool_names
from tests.test_agent_scoper import BRIEF, DECISION

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
DISPATCHES = {"scope_question", "research_policy"}
RAW_TOOLS = {
    "list_topics",
    "get_topic_card",
    "list_carriers",
    "get_carrier",
    "get_methods",
    "get_data_quality",
    "query_policy",
}


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(
        knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
    )


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


# --- visibility -----------------------------------------------------------------


async def test_dispatches_show_with_a_knowledge_config_and_no_project(
    deps: TurnDeps,
) -> None:
    names = await tool_names(deps)

    assert DISPATCHES <= names
    assert names.isdisjoint(RAW_TOOLS)


async def test_dispatches_show_with_a_project_at_every_stage(deps: TurnDeps) -> None:
    for stage in ("scoping", "pre-bundle", "post-oracle"):
        deps.project = ProjectDirInfo(
            project_id="11111111-1111-1111-1111-111111111111",
            workdir="/nonexistent",
            stage=stage,
        )
        names = await tool_names(deps)
        assert DISPATCHES <= names, stage
        assert names.isdisjoint(RAW_TOOLS), stage


async def test_dispatches_hidden_without_a_knowledge_config(deps: TurnDeps) -> None:
    deps.knowledge = None

    assert (await tool_names(deps)).isdisjoint(DISPATCHES)


# --- what the consultant gets back ----------------------------------------------


class _Ctx:
    """The slice of RunContext the dispatches read."""

    def __init__(self, deps: TurnDeps) -> None:
        from pydantic_ai.usage import RunUsage

        self.deps = deps
        self.usage = RunUsage()
        self.tool_call_id = "outer-1"


async def test_scope_question_returns_the_brief_as_a_dict(deps: TurnDeps) -> None:
    deps.model = object()  # type: ignore[assignment]  overridden below, never called

    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(tool_name="get_topic_card", args={"topic_id": "alpha"})
                ]
            )
        return _final(
            info, "ScopingDecision", DECISION | {"carriers": [], "method_ids": []}
        )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        result = await scope_question(_Ctx(deps), "wind?", ["DE"])

    # The approach is the card's text, copied by the code from the tool result.
    assert result["topic"]["approach"] == BRIEF["topic"]["approach"]
    assert result["topic"]["trade_offs"] == BRIEF["topic"]["trade_offs"]
    assert result["topic"]["questions"] == BRIEF["topic"]["questions"]
    assert "can_scope" not in result
    assert result["plain_summary"]


async def test_scope_question_failure_is_an_error_dict(deps: TurnDeps) -> None:
    deps.model = object()  # type: ignore[assignment]

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info, "ScopingFailure", {"error": "nothing fits", "nearest_topic": "beta"}
        )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        result = await scope_question(_Ctx(deps), "x?", ["DE"])

    assert result == {"error": "nothing fits", "nearest_topic": "beta"}


async def test_research_policy_returns_the_brief_as_a_dict(deps: TurnDeps) -> None:
    deps.model = object()  # type: ignore[assignment]

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info,
            "PolicyBrief",
            {
                "countries": ["DE"],
                "coverage": {"regulation": "complete"},
                "items": [],
                "gaps": ["no subsidy rows"],
                "plain_summary": "A coal exit is law.",
            },
        )

    with policy_agent.override(model=FunctionModel(model_fn)):
        result = await research_policy(
            _Ctx(deps), "coal?", ["de"], technologies=["coal"]
        )

    assert result["countries"] == ["DE"]
    assert result["gaps"] == ["no subsidy rows"]


async def test_dispatches_refuse_without_a_model(deps: TurnDeps) -> None:
    assert deps.model is None

    scoped = await scope_question(_Ctx(deps), "q", ["DE"])
    researched = await research_policy(_Ctx(deps), "q", "all")

    assert "No model" in scoped["error"]
    assert "No model" in researched["error"]


async def test_scope_question_forwards_carriers(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps.model = object()  # type: ignore[assignment]
    seen: dict[str, object] = {}

    async def fake_run_scoper(_deps: TurnDeps, **kwargs: object) -> ScopingBrief:
        seen.update(kwargs)
        return ScopingBrief.model_validate(BRIEF)

    monkeypatch.setattr(
        "pypsa_app.backend.agent.scope_tools.run_scoper", fake_run_scoper
    )

    result = await scope_question(
        _Ctx(deps),
        "wind?",
        ["DE"],
        carriers=["wind"],
        sectors=["electricity"],
        topic_id="alpha",
        follow_up=True,
    )

    assert seen["carriers"] == ["wind"]
    assert seen["sectors"] == ["electricity"]
    assert seen["topic_id"] == "alpha"
    assert seen["follow_up"] is True
    assert result["carriers"][0]["id"] == "wind"
    assert result["carriers_needed"] is False
