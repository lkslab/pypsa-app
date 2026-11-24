"""Tests for subagent definition, registration and the boot-time registry check."""

from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import BaseModel
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import subagents
from pypsa_app.backend.agent.subagents import (
    Brief,
    RegisteredSubagent,
    SubagentDeps,
    define,
    register,
    verify_registry,
    verify_subagent_models,
)
from pypsa_app.backend.agent.tree import Tree, TreeError, load_tree

FIXTURES = Path(__file__).parents[2] / "fixtures" / "context"


class _Out(BaseModel):
    answer: str = ""


@pytest.fixture
def tree() -> Tree:
    return load_tree(FIXTURES / "valid")


def _helper(tree: Tree, *tools: str, name: str = "helper") -> RegisteredSubagent[_Out]:
    toolset: FunctionToolset[SubagentDeps] = FunctionToolset()
    for tool in tools:

        def fn() -> str:
            return ""

        toolset.add_function(fn, name=tool)
    spec = define(tree, "helper", output_type=_Out, toolsets=[toolset], requires=())
    if name == "helper":
        return spec
    return replace(spec, name=name)


def test_define_reads_the_tree_config(tree: Tree) -> None:
    spec = _helper(tree)
    assert spec.name == "helper"
    assert spec.request_limit == 10
    assert spec.instructions.strip() == "Helper subagent body."


def test_define_unknown_name_raises(tree: Tree) -> None:
    with pytest.raises(TreeError):
        define(tree, "nope", output_type=_Out, toolsets=[])


def test_define_primary_name_raises(tree: Tree) -> None:
    with pytest.raises(TreeError):
        define(tree, "main", output_type=_Out, toolsets=[])


def test_verify_passes_with_matching_registry(tree: Tree) -> None:
    verify_registry(tree, {"helper": _helper(tree, "read")}, {"delegate"})


def test_verify_fails_on_empty_registry(tree: Tree) -> None:
    with pytest.raises(TreeError, match="helper"):
        verify_registry(tree, {}, set())


def test_verify_fails_on_spec_the_tree_lacks(tree: Tree) -> None:
    registry = {"helper": _helper(tree), "ghost": _helper(tree, name="ghost")}
    with pytest.raises(TreeError, match="ghost"):
        verify_registry(tree, registry, set())


def test_verify_fails_on_delegating_tool(tree: Tree) -> None:
    spec = _helper(tree, "read", "delegate")
    with pytest.raises(TreeError, match="delegate"):
        verify_registry(tree, {"helper": spec}, {"delegate"})


def test_register_twice_raises(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subagents, "REGISTRY", {})
    spec = _helper(tree)
    register(spec)
    with pytest.raises(ValueError, match="already registered"):
        register(spec)


def test_verify_subagent_models_accepts_known_names_and_ids(tree: Tree) -> None:
    verify_subagent_models({"helper": "m1"}, {"helper": _helper(tree)}, ["m1", "m2"])


def test_verify_subagent_models_refuses_an_unknown_name(tree: Tree) -> None:
    with pytest.raises(TreeError, match="ghost"):
        verify_subagent_models({"ghost": "m1"}, {"helper": _helper(tree)}, ["m1"])


def test_verify_subagent_models_refuses_an_id_outside_the_catalogue(tree: Tree) -> None:
    with pytest.raises(TreeError, match="m9"):
        verify_subagent_models({"helper": "m9"}, {"helper": _helper(tree)}, ["m1"])


def test_define_keeps_the_brief_builder(tree: Tree) -> None:
    async def build(ctx: object, prose: str) -> Brief:
        return Brief(prose)

    spec = define(tree, "helper", output_type=_Out, toolsets=[], brief=build)  # type: ignore[arg-type]
    assert spec.brief is build
    assert _helper(tree).brief is None
