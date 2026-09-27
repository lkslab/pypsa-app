"""Grant-derived toolsets and the cached Agent builder.

Runs the built Agent directly against a hand-built `SubagentDeps`. `TestModel`
inspects which tools the model was offered, `FunctionModel` drives an actual
tool call through the built agent for the scope-refusal and
instructions-caching tests.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic_ai import RunContext
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from agent.deps import TurnDeps
from agent.executor import LocalExecutor
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from agent.subagent_tools import build_agent
from agent.subagents import (
    ArtifactsGrant,
    DispatchGrant,
    FiguresGrant,
    KnowledgeGrant,
    ShellGrant,
    SubagentDeps,
    WorkdirReadGrant,
    WorkdirWriteGrant,
    register,
    unregister,
)
from tests.helpers.subagents import FixtureInput, fixture_config

PROJECT_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )


@pytest.fixture
def project(tmp_path: Path) -> ProjectDirInfo:
    workdir = tmp_path / "projects" / PROJECT_ID
    workdir.mkdir(parents=True)
    return ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(workdir)
    )


@pytest.fixture
async def turn(
    exec_config: ExecConfig, project: ProjectDirInfo
) -> AsyncIterator[TurnDeps]:
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            exec_config=exec_config,
            project=project,
            executor=LocalExecutor(),
        )


def _sub_deps(turn: TurnDeps, **state_overrides: Any) -> SubagentDeps[FixtureInput]:
    fields: dict[str, Any] = {"question": "What is the peak load?"}
    fields.update(state_overrides)
    return SubagentDeps(
        turn=turn, name="fixture_scout", call_id=None, state=FixtureInput(**fields)
    )


async def _function_tool_names(agent: Any, deps: SubagentDeps[Any]) -> set[str]:
    model = TestModel(call_tools=[])
    await agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


def _retry_prompts(messages: list[ModelMessage]) -> list[RetryPromptPart]:
    return [
        part
        for message in messages
        for part in message.parts
        if isinstance(part, RetryPromptPart)
    ]


# --- grant -> tools mapping --------------------------------------------------


async def test_no_grants_means_no_tools(turn: TurnDeps) -> None:
    config = fixture_config(name="scout-none", grants=())
    agent = build_agent(config)

    assert await _function_tool_names(agent, _sub_deps(turn)) == set()


async def test_knowledge_grant_exposes_exactly_its_tools(turn: TurnDeps) -> None:
    turn.knowledge = KnowledgeConfig(root="/fake")
    config = fixture_config(name="scout-knowledge", grants=(KnowledgeGrant(),))
    agent = build_agent(config)

    names = await _function_tool_names(agent, _sub_deps(turn))

    assert names == {
        "list_topics",
        "get_topic_card",
        "get_carrier",
        "get_method",
        "get_data_quality",
    }


async def test_knowledge_grant_hidden_without_knowledge_config(turn: TurnDeps) -> None:
    config = fixture_config(name="scout-no-knowledge", grants=(KnowledgeGrant(),))
    agent = build_agent(config)
    assert turn.knowledge is None

    assert await _function_tool_names(agent, _sub_deps(turn)) == set()


async def test_workdir_read_grant_exposes_read_file(turn: TurnDeps) -> None:
    config = fixture_config(
        name="scout-read", grants=(WorkdirReadGrant(prefixes=("results",)),)
    )
    agent = build_agent(config)

    assert await _function_tool_names(agent, _sub_deps(turn)) == {"read_file"}


async def test_workdir_write_grant_exposes_write_and_edit(turn: TurnDeps) -> None:
    config = fixture_config(
        name="scout-write", grants=(WorkdirWriteGrant(prefixes=("notes",)),)
    )
    agent = build_agent(config)

    names = await _function_tool_names(agent, _sub_deps(turn))

    assert names == {"write_file", "edit_file"}


async def test_shell_grant_exposes_run_shell_and_run_python(turn: TurnDeps) -> None:
    config = fixture_config(name="scout-shell", grants=(ShellGrant(),))
    agent = build_agent(config)

    names = await _function_tool_names(agent, _sub_deps(turn))

    assert names == {"run_shell", "run_python"}


async def test_artifacts_grant_exposes_the_three_artifact_tools(turn: TurnDeps) -> None:
    config = fixture_config(name="scout-artifacts", grants=(ArtifactsGrant(),))
    agent = build_agent(config)

    names = await _function_tool_names(agent, _sub_deps(turn))

    assert names == {"read_artifact", "write_artifact", "edit_artifact"}


async def test_figures_grant_exposes_the_three_figure_tools(turn: TurnDeps) -> None:
    config = fixture_config(name="scout-figures", grants=(FiguresGrant(),))
    agent = build_agent(config)

    assert await _function_tool_names(agent, _sub_deps(turn)) == {
        "attach_figure",
        "create_figure",
        "regenerate_figure",
    }


async def test_dispatch_grant_exposes_other_registered_configs_dispatcher(
    turn: TurnDeps,
) -> None:
    other = fixture_config(name="scout-other")
    register(other)
    try:
        config = fixture_config(name="scout-dispatch", grants=(DispatchGrant(),))
        agent = build_agent(config)

        names = await _function_tool_names(agent, _sub_deps(turn))

        assert "scout-other" in names
    finally:
        unregister("scout-other")


async def test_dispatch_grant_hides_a_peer_whose_gate_is_false(turn: TurnDeps) -> None:
    """The subagent side must apply the same per-request gate the consultant's
    own dispatch_toolset does, not just offer every registered peer."""
    gated_off = fixture_config(name="scout-gated-off", gate=lambda deps: False)
    register(gated_off)
    try:
        config = fixture_config(name="scout-dispatch-gate", grants=(DispatchGrant(),))
        agent = build_agent(config)

        names = await _function_tool_names(agent, _sub_deps(turn))

        assert "scout-gated-off" not in names
    finally:
        unregister("scout-gated-off")


async def test_dispatch_grant_reflects_registry_changes_after_build(
    turn: TurnDeps,
) -> None:
    """A peer registered after the agent was built must show up, and one
    unregistered afterward must disappear. The registry is resolved live, not
    snapshotted at `build_agent` time."""
    config = fixture_config(name="scout-dispatch-live", grants=(DispatchGrant(),))
    agent = build_agent(config)

    names_before = await _function_tool_names(agent, _sub_deps(turn))
    assert "scout-late-arrival" not in names_before

    late = fixture_config(name="scout-late-arrival")
    register(late)
    try:
        names_after_register = await _function_tool_names(agent, _sub_deps(turn))
        assert "scout-late-arrival" in names_after_register
    finally:
        unregister("scout-late-arrival")

    names_after_unregister = await _function_tool_names(agent, _sub_deps(turn))
    assert "scout-late-arrival" not in names_after_unregister


# --- scope refusal ------------------------------------------------------------


async def test_write_outside_scope_is_refused_with_the_scope_message(
    turn: TurnDeps,
) -> None:
    config = fixture_config(
        name="scout-scope",
        grants=(WorkdirWriteGrant(prefixes=("notes",)),),
        output_model=None,
    )
    agent = build_agent(config)
    deps = _sub_deps(turn)
    call_count = 0

    def call_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="write_file",
                        args={"path": "config/base.yaml", "content": "x"},
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content="done")])

    with agent.override(model=FunctionModel(call_model)):
        result = await agent.run("write a file", deps=deps)

    retries = _retry_prompts(result.all_messages())
    assert len(retries) == 1
    content = retries[0].content
    assert isinstance(content, str)
    assert "outside this subagent's write scope" in content
    assert "notes/" in content


# --- instructions ------------------------------------------------------------


async def test_string_instructions_reach_the_request(turn: TurnDeps) -> None:
    config = fixture_config(
        name="scout-string-instr", instructions="Answer briefly.", grants=()
    )
    agent = build_agent(config)

    model = TestModel(call_tools=[])
    result = await agent.run("hi", deps=_sub_deps(turn), model=model)

    instructions = result.all_messages()[0].instructions or ""
    assert "Answer briefly." in instructions


async def test_callable_instructions_receive_deps_and_cache_on_state(
    turn: TurnDeps,
) -> None:
    calls: list[str] = []

    def dynamic_instructions(ctx: RunContext[SubagentDeps[FixtureInput]]) -> str:
        if not ctx.deps.state.detail:
            ctx.deps.state.detail = "fetched-once"
            calls.append("fetched")
        else:
            calls.append("cached")
        return f"detail: {ctx.deps.state.detail}"

    config = fixture_config(
        name="scout-callable-instr",
        instructions=dynamic_instructions,
        grants=(ShellGrant(),),
        output_model=None,
    )
    agent = build_agent(config)
    deps = _sub_deps(turn)
    call_count = 0

    def call_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="run_shell", args={"command": "echo hi"})]
            )
        return ModelResponse(parts=[TextPart(content="done")])

    with agent.override(model=FunctionModel(call_model)):
        await agent.run("go", deps=deps)

    assert calls == ["fetched", "cached"]
    assert deps.state.detail == "fetched-once"


# --- halt ----------------------------------------------------------------------


async def test_halt_notice_appears_and_tools_vanish_after_halt(turn: TurnDeps) -> None:
    config = fixture_config(name="scout-halt", grants=(ShellGrant(),))
    agent = build_agent(config)
    deps = _sub_deps(turn)
    turn.halt = "monitor mon-1 armed on task workflow clone"

    model = TestModel(call_tools=[])
    result = await agent.run("hi", deps=deps, model=model)

    assert model.last_model_request_parameters.function_tools == []
    instructions = result.all_messages()[0].instructions or ""
    assert "Tools are off for the rest of this turn" in instructions
    assert "monitor mon-1 armed on task workflow clone" in instructions


# --- build_agent caching ------------------------------------------------------


def test_build_agent_returns_same_object_for_the_same_config() -> None:
    config = fixture_config(name="scout-cache-a")

    assert build_agent(config) is build_agent(config)


def test_build_agent_returns_a_fresh_object_for_a_rebuilt_config() -> None:
    config_a = fixture_config(name="scout-cache-b", grants=(ShellGrant(),))
    config_b = fixture_config(name="scout-cache-b", grants=(ArtifactsGrant(),))

    assert build_agent(config_a) is not build_agent(config_b)
