"""Tests for subagent definition, registration and the boot-time registry check."""

from pathlib import Path

import pytest
from pydantic import BaseModel
from pydantic_ai.toolsets import FunctionToolset

from agent import subagents
from agent.context import ContextError, ContextTree, load_tree
from agent.subagents import (
    SubagentDeps,
    SubagentSpec,
    define,
    register,
    verify_registry,
)

FIXTURES = Path(__file__).parent / "fixtures" / "context"


class _In(BaseModel):
    text: str = ""


class _Out(BaseModel):
    answer: str = ""


@pytest.fixture
def tree() -> ContextTree:
    return load_tree(FIXTURES / "valid")


def _helper(
    tree: ContextTree, *tools: str, name: str = "helper"
) -> SubagentSpec[_In, _Out]:
    toolset: FunctionToolset[SubagentDeps[_In]] = FunctionToolset()
    for tool in tools:

        def fn() -> str:
            return ""

        toolset.add_function(fn, name=tool)
    spec = define(tree, "helper", input_type=_In, output_type=_Out, toolsets=[toolset])
    if name == "helper":
        return spec
    return SubagentSpec(
        name=name,
        description=spec.description,
        instructions=spec.instructions,
        request_limit=spec.request_limit,
        input_type=_In,
        output_type=_Out,
        agent=spec.agent,
    )


def test_define_reads_the_tree_config(tree: ContextTree) -> None:
    spec = _helper(tree)
    assert spec.name == "helper"
    assert spec.request_limit == 10
    assert spec.instructions.strip() == "Helper subagent body."


def test_define_unknown_name_raises(tree: ContextTree) -> None:
    with pytest.raises(ContextError):
        define(tree, "nope", input_type=_In, output_type=_Out, toolsets=[])


def test_define_primary_name_raises(tree: ContextTree) -> None:
    with pytest.raises(ContextError):
        define(tree, "main", input_type=_In, output_type=_Out, toolsets=[])


def test_verify_passes_with_matching_registry(tree: ContextTree) -> None:
    verify_registry(tree, {"helper": _helper(tree, "read")}, {"delegate"})


def test_verify_fails_on_empty_registry(tree: ContextTree) -> None:
    with pytest.raises(ContextError, match="helper"):
        verify_registry(tree, {}, set())


def test_verify_fails_on_spec_the_tree_lacks(tree: ContextTree) -> None:
    registry = {"helper": _helper(tree), "ghost": _helper(tree, name="ghost")}
    with pytest.raises(ContextError, match="ghost"):
        verify_registry(tree, registry, set())


def test_verify_fails_on_delegating_tool(tree: ContextTree) -> None:
    spec = _helper(tree, "read", "delegate")
    with pytest.raises(ContextError, match="delegate"):
        verify_registry(tree, {"helper": spec}, {"delegate"})


def test_register_twice_raises(
    tree: ContextTree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subagents, "REGISTRY", {})
    spec = _helper(tree)
    register(spec)
    with pytest.raises(ValueError, match="already registered"):
        register(spec)
