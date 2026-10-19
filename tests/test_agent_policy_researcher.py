"""The policy researcher: one registry read up front, judgement in the model.

The dispatch prefetches the registry and the specs into the prompt, so the
common brief costs no nested tool call; `query_policy` is the one follow-up.
"""

from pathlib import Path

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.messages import (
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from pypsa_app.backend.agent.artifact_tools import render_specs
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.policy_researcher import (
    POLICY_REQUEST_LIMIT,
    PolicyBrief,
    PolicyFailure,
    policy_agent,
    run_policy_researcher,
)
from pypsa_app.backend.agent.registry import record_ids
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import create_session_dir, session_dir
from pypsa_app.backend.schemas.agent import ToolCallPart as CallPart
from pypsa_app.backend.schemas.turn import KnowledgeConfig, ProjectDirInfo
from pypsa_app.backend.services.agent import artifacts
from tests.helpers.agent import bare_deps, deps_for, tool_calls
from tests.helpers.agent_monitors import add_session
from tests.helpers.agent_services import stub_service

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT = ProjectDirInfo(
    project_id="11111111-1111-1111-1111-111111111111",
    workdir="/nonexistent",
    stage="scoping",
)
SPECS = """\
schema_version: "1"
keys:
  question: {value: "What does offshore wind cost by 2030?", why: user's words}
  planning_horizons: {value: [2030], why: single year}
  emissions_target: {value: null, why: none agreed yet}
  carriers: {value: [offshore-wind], why: the technology at stake}
  policy: {value: "the offshore wind target", why: the user's instrument}
"""


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)))


@pytest.fixture
def session_deps(store_env) -> TurnDeps:
    """Deps over committed rows: a session with a dir, its specs written."""
    db, user, project = store_env
    session = add_session(db, user, project)
    create_session_dir(project, session.id)
    (session_dir(project, session.id) / "specs.yaml").write_text(SPECS)
    return deps_for(
        db,
        user=user,
        project_row=project,
        session=session,
        project=PROJECT,
        knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
    )


def _prompt(messages) -> str:
    part = next(p for p in messages[0].parts if isinstance(p, UserPromptPart))
    assert isinstance(part.content, str)
    return part.content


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


def _calls(deps: TurnDeps) -> list[CallPart]:
    """The tool-call parts the nested run forwarded; the rest of its events
    (results, the delegation record) are run_nested's own, tested there."""
    assert deps.events is not None
    out = []
    while not deps.events.empty():
        out.append(deps.events.get_nowait())
    return tool_calls(out)


def _brief(info: AgentInfo, coal_id: str) -> ModelResponse:
    return _final(
        info,
        "PolicyBrief",
        {
            "countries": ["DE"],
            "coverage": {"regulation": "complete"},
            "items": [
                {
                    "table": "regulation",
                    "record_id": coal_id,
                    "name": "Kohleausstiegsgesetz (KVBG)",
                    "summary": "Coal generation exits under a statutory date.",
                    "source_url": "https://www.gesetze-im-internet.de/kvbg",
                    "relevance": "removes coal before the 2040 horizon",
                }
            ],
            "background": [
                {
                    "table": "regulation",
                    "record_id": "DE-R-KSG",
                    "name": "Bundes-Klimaschutzgesetz",
                    "source_url": "https://www.bundesregierung.de/",
                    "note": "economy-wide framework, not a coal constraint",
                }
            ],
            "gaps": [],
            "plain_summary": "Germany has a statutory coal exit.",
        },
    )


async def test_the_brief_comes_from_the_prefetched_prompt_without_a_tool_call(
    deps: TurnDeps,
) -> None:
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = _prompt(messages)
        return _brief(info, "DE-coal-phaseout-2038-kvbg")

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps,
            question="What does the coal phase-out cost?",
            countries=["de"],
            technologies=["coal"],
            usage=RunUsage(),
            parent_id="policy-1",
        )

    assert isinstance(outcome, PolicyBrief)
    assert outcome.items[0].record_id in record_ids(FIXTURE_ROOT, "regulation")
    assert outcome.background[0].record_id == "DE-R-KSG"
    prompt = seen["prompt"]
    assert prompt.startswith(
        "Question: What does the coal phase-out cost?\nCountries: DE"
    )
    assert "Technologies: coal" in prompt
    assert "no specs (no project in this session)" in prompt
    assert "Registry coverage for DE:" in prompt
    assert "- regulation: complete," in prompt
    assert "record_id: DE-coal-phaseout-2038-kvbg" in prompt
    assert "- assets: missing, not collected" in prompt
    assert _calls(deps) == []


async def test_a_follow_up_query_is_the_only_nested_call(deps: TurnDeps) -> None:
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call(
                "query_policy",
                country="DE",
                tables=["assets"],
                technologies=["offshore"],
            )
        seen["assets"] = _last_part(messages, "query_policy", ToolReturnPart).content
        return _brief(info, "DE-coal-phaseout-2038-kvbg")

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps,
            question="What offshore fleet exists?",
            countries=["DE"],
            technologies=["offshore"],
            usage=RunUsage(),
            parent_id="policy-2",
        )

    assert isinstance(outcome, PolicyBrief)
    rows = seen["assets"]["tables"]["assets"]["rows"]
    assert [r["record_id"] for r in rows] == ["DE-wind_offshore-borkum3-2025"]
    calls = _calls(deps)
    assert [c.name for c in calls] == ["query_policy"]
    assert all(c.agent == "policy_researcher" for c in calls)
    assert all(c.parent_id == "policy-2" for c in calls)


async def test_the_specs_is_read_from_the_session_into_the_prompt(
    session_deps: TurnDeps,
) -> None:
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = _prompt(messages)
        return _brief(info, "DE-coal-phaseout-2038-kvbg")

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            session_deps, question="offshore?", countries=["DE"], usage=RunUsage()
        )

    assert isinstance(outcome, PolicyBrief)
    prompt = seen["prompt"]
    assert "Study framing (specs.yaml):" in prompt
    assert "planning_horizons: [2030] (single year)" in prompt
    assert "emissions_target: None (none agreed yet)" in prompt
    assert "no specs" not in prompt


async def test_an_unreadable_specs_leaves_the_prompt_without_one(
    session_deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = _prompt(messages)
        return _brief(info, "DE-coal-phaseout-2038-kvbg")

    stub_service(
        monkeypatch,
        artifacts,
        "read_artifact",
        raises=DomainError("no session dir", status_code=404),
    )
    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            session_deps, question="offshore?", countries=["DE"], usage=RunUsage()
        )

    assert isinstance(outcome, PolicyBrief)
    assert "no specs" in seen["prompt"]


def test_render_specs_handles_the_scaffold_and_bad_yaml() -> None:
    assert render_specs('schema_version: "1"\nkeys: {}\n') == "no keys settled yet"
    assert render_specs("keys: [\n") == "specs.yaml could not be parsed"
    assert render_specs("keys:\n  countries: {value: all}\n") == "countries: all"


async def test_a_missing_registry_fails_without_a_model_request(
    deps: TurnDeps, tmp_path: Path
) -> None:
    (tmp_path / "policy").mkdir()
    deps.knowledge = KnowledgeConfig(root=str(tmp_path))

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        msg = "the model must not run"
        raise AssertionError(msg)

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps, question="targets?", countries=["DE"], usage=RunUsage()
        )

    assert isinstance(outcome, PolicyFailure)
    assert "coverage" in outcome.error
    assert str(tmp_path) not in outcome.error


async def test_nothing_usable_comes_back_as_a_failure(deps: TurnDeps) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(info, "PolicyFailure", {"error": "no rows for ZZ"})

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps, question="targets?", countries=["ZZ"], usage=RunUsage()
        )

    assert isinstance(outcome, PolicyFailure)
    assert outcome.error == "no rows for ZZ"


async def test_the_request_cap_is_tight(deps: TurnDeps) -> None:
    """A looping researcher hits the cap after a few follow-ups, never eight."""
    assert POLICY_REQUEST_LIMIT <= 4

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _call("query_policy", country="DE", tables=["assets"])

    with policy_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_policy_researcher(
            deps, question="loop", countries=["DE"], usage=RunUsage()
        )

    assert isinstance(outcome, PolicyFailure)
    assert len(_calls(deps)) == POLICY_REQUEST_LIMIT


async def test_query_policy_retries_on_an_unknown_technology(deps: TurnDeps) -> None:
    from pypsa_app.backend.agent.policy_tools import query_policy_impl

    with pytest.raises(ModelRetry, match="warp"):
        await query_policy_impl(
            deps, "DE", tables=None, technologies=["warp"], year=None, scenario=None
        )


def test_the_researcher_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["policy_researcher"]

    assert spec.agent is policy_agent
    assert spec.source == (
        "src/pypsa_app/backend/agent/context/agents/policy_researcher.md"
    )
    assert "directly relevant" in spec.instructions
    assert "background" in spec.instructions
