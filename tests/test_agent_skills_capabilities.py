"""Tests for exposing a context tree's skills as pydantic-ai deferred capabilities.

`skill_capabilities` (in `agent.context`) turns each `SkillSpec` into a
`Capability(defer_loading=True)`. A throwaway agent built the same way
`tools.py` builds its own, over `tests/fixtures/context/valid` (one skill,
`demo`), is driven by `FunctionModel` to exercise the framework's real
runtime behavior instead of assuming a shape for it.

pydantic-ai's own behavior, verified here rather than assumed. A deferred
capability's `instructions=` text never joins the agent's persistent system
prompt (`CombinedCapability.get_instructions` skips every `defer_loading`
capability unconditionally, by design, to keep the catalog's prompt-cache
prefix stable). It reaches the model exactly once, embedded in the
`load_capability` tool's own return value, which then rides in message
history like any other tool result. That it starts loaded from history is
observable because a second `load_capability("demo")` call is bounced with
a `ModelRetry` carrying `already available` instead of returning the body
again.
"""

from pathlib import Path

import httpx
from pydantic_ai import Agent
from pydantic_ai.messages import (
    LoadCapabilityReturnPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent.context import LOAD_TOOL_NAME, load_tree, skill_capabilities
from agent.deps import TurnDeps
from agent.tools import agent as packaged_agent

FIXTURES = Path(__file__).parent / "fixtures" / "context"


def _fixture_agent() -> Agent[None, str]:
    """A throwaway agent built the way `tools.py` builds its own, over the
    fixture tree that carries one skill (`demo`)."""
    tree = load_tree(FIXTURES / "valid")
    return Agent(instructions=None, capabilities=skill_capabilities(tree))


def _requests(messages: list[ModelMessage]) -> list[ModelRequest]:
    return [m for m in messages if isinstance(m, ModelRequest)]


async def test_fixture_tree_advertises_load_capability_naming_demo() -> None:
    agent = _fixture_agent()
    captured: list[AgentInfo] = []

    def call_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured.append(info)
        return ModelResponse(parts=[TextPart(content="ok")])

    with agent.override(model=FunctionModel(call_model)):
        result = await agent.run("hi")

    assert captured, "the model was never called"
    assert {t.name for t in captured[0].function_tools} == {LOAD_TOOL_NAME}
    instructions = _requests(result.all_messages())[0].instructions
    assert instructions is not None
    assert "demo" in instructions
    assert LOAD_TOOL_NAME in instructions


async def test_loading_demo_returns_its_body_as_the_tool_return() -> None:
    agent = _fixture_agent()
    call_count = 0

    def call_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name=LOAD_TOOL_NAME, args={"id": "demo"})]
            )
        return ModelResponse(parts=[TextPart(content="done")])

    with agent.override(model=FunctionModel(call_model)):
        result = await agent.run("hi")

    messages = result.all_messages()
    load_request = _requests(messages)[1]
    return_part = load_request.parts[-1]
    assert isinstance(return_part, LoadCapabilityReturnPart)
    assert return_part.content == {"instructions": "Demo skill body."}


async def test_second_run_over_the_load_history_starts_loaded() -> None:
    """A second run whose `message_history` carries the load call/return pair
    starts with `demo` already loaded. A model that (redundantly) calls
    `load_capability("demo")` again gets bounced with an `already available`
    retry rather than the body a second time, since the framework reconstructs
    loaded-capability state from that pair in history rather than from any
    app-tracked flag.
    """
    agent = _fixture_agent()
    first_call_count = 0

    def load_once(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal first_call_count
        first_call_count += 1
        if first_call_count == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name=LOAD_TOOL_NAME, args={"id": "demo"})]
            )
        return ModelResponse(parts=[TextPart(content="done")])

    with agent.override(model=FunctionModel(load_once)):
        first_result = await agent.run("hi")
    history = first_result.all_messages()

    second_call_count = 0

    def reload_attempt(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal second_call_count
        second_call_count += 1
        if second_call_count == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name=LOAD_TOOL_NAME, args={"id": "demo"})]
            )
        return ModelResponse(parts=[TextPart(content="again")])

    with agent.override(model=FunctionModel(reload_attempt)):
        second_result = await agent.run("again", message_history=history)

    new_messages = second_result.all_messages()[len(history) :]
    retry_request = _requests(new_messages)[1]
    retry_part = retry_request.parts[-1]
    assert isinstance(retry_part, RetryPromptPart)
    assert isinstance(retry_part.content, str)
    assert "already available" in retry_part.content


async def test_packaged_agent_offers_load_capability_for_both_skills() -> None:
    """The packaged tree ships the study and the playground as skills, so the
    agent carries `load_capability` and its catalog names both."""
    captured: list[AgentInfo] = []
    requests: list[ModelMessage] = []

    def call_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured.append(info)
        requests.append(messages[-1])
        return ModelResponse(parts=[TextPart(content="ok")])

    async with httpx.AsyncClient() as client:
        deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=client)
        with packaged_agent.override(model=FunctionModel(call_model)):
            # infer_name=False, or pydantic-ai caches this frame's local variable
            # name onto the shared singleton, renaming its `invoke_agent` span
            # for every other test in the session.
            await packaged_agent.run("hi", deps=deps, infer_name=False)

    assert captured, "the model was never called"
    assert LOAD_TOOL_NAME in {t.name for t in captured[0].function_tools}
    catalog = str(getattr(requests[0], "instructions", ""))
    assert "study" in catalog
    assert "playground" in catalog
