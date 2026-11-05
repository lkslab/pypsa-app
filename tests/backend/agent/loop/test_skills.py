"""The loop's SSE events: skill loading, the halt and the clone workflow."""

import json

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import (
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.turn_sink import (
    MonitorsChanged,
)
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.backend.agent.loop.helpers import MONITOR_ID, _created, _exec_request
from tests.support.agent import EXEC_CONFIG, collect_events, make_turn, of
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import stub_service


def test_turn_deps_carry_no_exec_without_the_turns_exec_config() -> None:
    surface = CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())

    assert turn_deps(make_turn(exec=None), surface).exec is None


def test_turn_deps_carry_no_exec_without_a_call_surface() -> None:
    assert turn_deps(make_turn(exec=EXEC_CONFIG), None).exec is None


def test_turn_deps_exec_wraps_the_config_and_the_surface() -> None:
    surface = CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())

    deps = turn_deps(make_turn(exec=EXEC_CONFIG), surface)

    assert deps.exec is not None
    assert deps.exec.config == EXEC_CONFIG
    assert deps.exec.executor is surface.executor
    assert deps.exec.envs is surface.envs


STUDY_TOOLS = {"settle_spec", "submit_bundle", "check_study"}


def _tool_names(info: AgentInfo) -> set[str]:
    return {t.name for t in info.function_tools}


async def test_load_skill_widens_the_next_request_in_the_same_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        if len(messages) == 1:
            args = json.dumps({"skill": "study"})
            yield {0: DeltaToolCall(name="load_skill", json_args=args)}
        else:
            yield "Loaded."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert len(infos) == 2
    assert "load_skill" in _tool_names(infos[0])
    assert not STUDY_TOOLS & _tool_names(infos[0])
    assert STUDY_TOOLS <= _tool_names(infos[1])
    body = TREE.skill("study").body.strip()
    assert body not in instructions[0]
    assert body in instructions[1]
    line = f"- study: {TREE.skill('study').description}"
    assert line in instructions[0]
    assert line in instructions[1]


async def test_request_skills_offer_study_tools_without_a_load_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(skills=["study"]))

    assert STUDY_TOOLS <= _tool_names(infos[0])
    assert TREE.skill("study").body.strip() in instructions[0]


async def test_load_skill_unknown_name_retries_and_keeps_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []
    retries: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "nope"}')}
        else:
            retries.append(str(messages[-1].parts[0].content))
            yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert "No skill named 'nope'. Known skills: study." in retries[0]
    assert not STUDY_TOOLS & _tool_names(infos[1])
    assert "load_skill" in _tool_names(infos[1])


async def test_load_skill_twice_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    results: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) < 4:
            yield {0: DeltaToolCall(name="load_skill", json_args='{"skill": "study"}')}
        else:
            results.append(str(messages[-1].parts[0].content))
            yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert "'already': True" in results[0]


async def test_halt_strips_the_load_tool_too(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created("c"))
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert "load_skill" in _tool_names(infos[0])
    assert infos[1].function_tools == []


async def test_clone_workflow_does_not_halt_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clone in flight leaves tools on and tells the model nothing to end on."""
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        returns=AgentWorkflowClonedResponse(monitor_id=MONITOR_ID),
    )
    infos: list[AgentInfo] = []
    instructions: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        instructions.append(messages[-1].instructions or "")
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="clone_workflow", json_args="{}")}
        else:
            yield "Cloning."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(of(events, MonitorsChanged)) == 1
    assert len(infos) == 2
    assert len(infos[1].function_tools) > 0
    assert "end your reply" not in instructions[1]
    assert "Tools are off" not in instructions[1]
