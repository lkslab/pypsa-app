"""The policy researcher: coverage first, then the rows that bear on a question."""

import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent import knowledge_tools
from agent.deps import TurnDeps
from agent.policy_researcher import (
    PolicyBrief,
    PolicyFailure,
    policy_agent,
    run_policy_researcher,
)
from agent.registry import record_ids
from agent.schemas import KnowledgeConfig
from agent.subagents import SUBAGENTS

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    primed = {str(FIXTURE_ROOT)}
    monkeypatch.setattr(knowledge_tools, "_ready", primed)
    return primed


@pytest.fixture
async def deps(ready: set[str]):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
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


async def test_checks_coverage_then_queries_and_returns_cited_items(
    deps: TurnDeps,
) -> None:
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_policy_coverage", country="DE")
        if calls["n"] == 2:
            seen["coverage"] = _last_part(
                messages, "get_policy_coverage", ToolReturnPart
            ).content
            return _call("query_policy", country="DE", table="regulation")
        rows = _last_part(messages, "query_policy", ToolReturnPart).content["rows"]
        seen["rows"] = rows
        row = rows[0]
        return _final(
            info,
            "PolicyBrief",
            {
                "country": "DE",
                "coverage": seen["coverage"]["coverage"],
                "items": [
                    {
                        "table": "regulation",
                        "record_id": row["record_id"],
                        "name": row.get("instrument_name") or row.get("source", ""),
                        "summary": "Coal generation exits under a statutory date.",
                        "source_url": row.get("source_url", ""),
                        "relevance": "the exit date binds the study",
                    }
                ],
                "gaps": [],
                "plain_summary": "Germany has a statutory coal exit.",
            },
        )

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps,
            question="What does the coal phase-out cost?",
            country="de",
            technologies=["coal"],
            usage=RunUsage(),
            parent_id="policy-1",
        )

    assert isinstance(outcome, PolicyBrief)
    assert seen["coverage"]["country"] == "DE"
    assert outcome.items[0].record_id in record_ids(FIXTURE_ROOT, "regulation")
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    assert [d["name"] for n, d in events if n == "tool-call"] == [
        "get_policy_coverage",
        "query_policy",
    ]
    assert all(d["agent"] == "policy_researcher" for _, d in events)
    assert all(d["parent_id"] == "policy-1" for _, d in events)


async def test_nothing_usable_comes_back_as_a_failure(deps: TurnDeps) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_policy_coverage", country="ZZ")
        return _final(info, "PolicyFailure", {"error": "no rows for ZZ"})

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps, question="targets?", country="ZZ", usage=RunUsage()
        )

    assert isinstance(outcome, PolicyFailure)
    assert outcome.error == "no rows for ZZ"


def test_the_researcher_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["policy_researcher"]

    assert spec.agent is policy_agent
    assert spec.source == "src/agent/policy_researcher.py"
    assert "Coverage first" in spec.instructions
