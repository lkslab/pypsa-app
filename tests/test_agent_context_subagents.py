"""Tests for markdown subagents, the context tree's `mode: subagent` entries
turned into `SubagentConfig`s and registered into `agent.subagents`' shared
registry.

Uses the fixture `helper` subagent under `tests/fixtures/context/valid/` and
the same registry/dispatch seams `tests/test_agent_subagents.py` and
`tests/test_agent_dispatch_tool.py` exercise for the code-registered
`fixture_scout`.
"""

import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType

import httpx
import pytest
import respx
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from agent.context import ContextTree, load_tree, register_subagents, subagent_configs
from agent.deps import TurnDeps
from agent.loop import turn_events
from agent.schemas import (
    AppConfig,
    ExecConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from agent.subagents import (
    ShellGrant,
    SubagentConfig,
    WorkdirReadGrant,
    dispatcher_tool,
    get_config,
    register,
    unregister,
)
from tests.helpers.agent import tool_names

FIXTURES = Path(__file__).parent / "fixtures" / "context"
DISPATCH_URL = "http://app:8000/api/v1/agent/subagents"


@pytest.fixture
def registered_helper() -> Iterator[SubagentConfig[object]]:
    """Register every markdown subagent in the `valid` fixture tree (just
    `helper`), yield its config, unregister on teardown."""
    tree = load_tree(FIXTURES / "valid")
    register_subagents(tree)
    try:
        config = get_config("helper")
        assert config is not None
        yield config
    finally:
        unregister("helper")


def _read_only_helper_tree() -> ContextTree:
    """The `valid` tree with `helper`'s grants replaced by a bare
    `workdir-read`, so its gate depends only on `deps.project`."""
    base = load_tree(FIXTURES / "valid")
    helper = base.agents["helper"]
    read_only = helper.model_copy(update={"grants": (WorkdirReadGrant(),)})
    agents = dict(base.agents)
    agents["helper"] = read_only
    return dataclasses.replace(base, agents=MappingProxyType(agents))


@pytest.fixture
def registered_read_only_helper() -> Iterator[SubagentConfig[object]]:
    config = subagent_configs(_read_only_helper_tree())[0]
    register(config)
    try:
        yield config
    finally:
        unregister(config.name)


def _request(prompt: str = "ask the helper") -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt=prompt,
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


# --- registration ------------------------------------------------------------


def test_helper_subagent_registers_with_the_tree_grants_and_limit(
    registered_helper: SubagentConfig[object],
) -> None:
    assert registered_helper.name == "helper"
    assert registered_helper.grants == (
        WorkdirReadGrant(prefixes=("scripts",)),
        ShellGrant(),
    )
    assert registered_helper.request_limit == 10
    assert registered_helper.input_model.model_fields.keys() == {"task"}
    assert registered_helper.output_model is None


def test_helper_instructions_equal_the_body(
    registered_helper: SubagentConfig[object],
) -> None:
    tree = load_tree(FIXTURES / "valid")
    assert registered_helper.instructions == tree.agents["helper"].body


def test_dispatcher_tool_schema_has_exactly_one_task_string_field(
    registered_helper: SubagentConfig[object],
) -> None:
    tool = dispatcher_tool(registered_helper, lambda deps: deps)
    schema = tool.tool_def.parameters_json_schema
    assert set(schema["properties"]) == {"task"}
    assert schema["required"] == ["task"]
    assert schema["properties"]["task"]["type"] == "string"


def test_registering_the_fixture_twice_raises_value_error(
    registered_helper: SubagentConfig[object],
) -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(ValueError, match="helper"):
        register_subagents(tree)


# --- dispatch -----------------------------------------------------------------


@respx.mock
async def test_dispatch_posts_task_input_and_halts(
    registered_helper: SubagentConfig[object],
) -> None:
    route = respx.post(DISPATCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "monitor_id": "mon-1",
                "session_id": "s1",
                "name": "helper",
                "status": "pending",
            },
        )
    )
    received_info: list[AgentInfo] = []

    async def stream_model(messages: object, info: AgentInfo) -> object:
        received_info.append(info)
        if len(messages) == 1:  # type: ignore[arg-type]
            args = json.dumps({"task": "look over the scripts directory"})
            yield {0: DeltaToolCall(name="helper", json_args=args)}
        else:
            yield "Dispatched, I'll let you know."

    from agent.tools import agent

    # `helper` carries a workdir-read grant and a shell grant. The shell
    # grant needs both a project and an exec config to be satisfied, so both
    # are set here or the dispatcher tool would never be offered.
    request = _request()
    # The upstream dispatcher toolset is the study's (`agents/study.md`).
    request.skills = ["study"]
    request.project = ProjectDirInfo(project_id="p1", workdir="/fake")
    request.exec = ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(request)]

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body["name"] == "helper"
    assert body["input"] == {"task": "look over the scripts directory"}
    assert body["call_id"] is not None

    assert len(received_info) == 2
    assert received_info[1].function_tools == []

    history = next(d for n, d in events if n == "history")
    tool_return = next(
        part
        for message in history["messages"]
        for part in message["parts"]
        if part["part_kind"] == "tool-return"
    )
    assert tool_return["content"] == {
        "monitor_id": "mon-1",
        "session_id": "s1",
        "name": "helper",
        "status": "pending",
    }


# --- gate visibility -----------------------------------------------------------


async def test_workdir_read_subagent_hidden_without_project(
    registered_read_only_helper: SubagentConfig[object],
) -> None:
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(app_base_url="http://app", turn_token="tok", http=http)
        assert "helper" not in await tool_names(deps, skills={"study"})


async def test_workdir_read_subagent_visible_with_project(
    registered_read_only_helper: SubagentConfig[object],
) -> None:
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app",
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(project_id="p1", workdir="/fake"),
        )
        assert "helper" in await tool_names(deps, skills={"study"})
