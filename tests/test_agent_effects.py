"""The tool-effects registry, where every tool declares the resources it touches."""

from typing import Any

import pytest
from pydantic_ai.exceptions import UserError
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.subagents import REGISTRY, toolset_tool_names
from pypsa_app.backend.agent.tools import TOOLSETS, declared_tool_names, skill_toolset


def test_touched_lists_resources_sorted() -> None:
    assert effects.touched("submit_bundle") == ["project-contents", "runs", "session"]


def test_touched_empty_for_read_only_tool() -> None:
    assert effects.touched("read_file") == []


def test_artifact_writes_touch_reports_and_contents() -> None:
    for name in ("write_artifact", "edit_artifact", "save_report", "edit_report"):
        assert effects.touched(name) == ["project-contents", "reports"]


def test_nested_agent_tools_are_declared() -> None:
    """A nested agent's own tools (the runner's write_bundle, the scoper's
    get_methods) carry a declaration like any toolset's."""
    assert effects.touched("write_bundle") == []
    assert effects.touched("get_methods") == []


def test_nested_agent_registration_lands_on_the_agent() -> None:
    from pydantic_ai import Agent

    probe: Agent[None, str] = Agent()

    async def _agent_probe() -> str:
        return ""

    try:
        effects.tool(probe, touches=frozenset({"runs"}), retries=2)(_agent_probe)
        names: set[str] = set()
        for toolset in probe.toolsets:
            names |= toolset_tool_names(toolset)
        assert "_agent_probe" in names
        assert effects.touched("_agent_probe") == ["runs"]
    finally:
        effects.TOUCHES.pop("_agent_probe", None)


def test_touched_unregistered_name_raises() -> None:
    with pytest.raises(KeyError):
        effects.touched("no_such_tool")


def test_duplicate_registration_raises() -> None:
    toolset: FunctionToolset[Any] = FunctionToolset()

    async def _dup_probe() -> str:
        return ""

    try:
        effects.tool(toolset, touches=frozenset(), name="_dup_probe")(_dup_probe)
        with pytest.raises(UserError, match="_dup_probe"):
            effects.tool(toolset, touches=frozenset(), name="_dup_probe")(_dup_probe)
        assert effects.TOUCHES["_dup_probe"] == frozenset()
    finally:
        effects.TOUCHES.pop("_dup_probe", None)


def test_same_name_in_another_toolset_must_agree() -> None:
    first: FunctionToolset[Any] = FunctionToolset()
    second: FunctionToolset[Any] = FunctionToolset()

    async def _agree_probe() -> str:
        return ""

    try:
        effects.tool(first, touches=frozenset({"runs"}), name="_agree_probe")(
            _agree_probe
        )
        effects.tool(second, touches=frozenset({"runs"}), name="_agree_probe")(
            _agree_probe
        )
        third: FunctionToolset[Any] = FunctionToolset()
        with pytest.raises(RuntimeError, match="_agree_probe"):
            effects.tool(third, touches=frozenset(), name="_agree_probe")(_agree_probe)
    finally:
        effects.TOUCHES.pop("_agree_probe", None)


def test_verify_touches_raises_on_missing_and_extra() -> None:
    names = set(effects.TOUCHES)
    effects.verify_touches(names)
    with pytest.raises(RuntimeError, match="missing"):
        effects.verify_touches(names | {"undeclared"})
    with pytest.raises(RuntimeError, match="extra"):
        effects.verify_touches(names - {"submit_bundle"})


def test_every_tool_name_has_a_row() -> None:
    names: set[str] = set()
    for toolset in [*TOOLSETS.values(), skill_toolset]:
        names |= toolset_tool_names(toolset)
    agents = [spec.agent for spec in [*REGISTRY.values(), *SUBAGENTS.values()]]
    for owner in agents:
        for toolset in owner.toolsets:
            names |= toolset_tool_names(toolset)
    assert names == effects.TOUCHES.keys()
    assert declared_tool_names() == names
