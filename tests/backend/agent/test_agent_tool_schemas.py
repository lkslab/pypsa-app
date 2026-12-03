"""Every agent tool's parameter schema types each value, as OpenAI requires."""

import importlib
import pkgutil
from collections.abc import Iterator
from typing import Any

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend import agent as agent_package
from tests.support.agent import collect_events, exec_turn
from tests.support.agent_llm import patch_build_model

TYPED = {"type", "anyOf", "oneOf", "allOf", "$ref", "enum", "const"}


def _untyped(schema: Any, path: str) -> Iterator[str]:
    """The path of every value schema below `schema` that names no type."""
    if not isinstance(schema, dict):
        return
    for name, sub in schema.get("properties", {}).items():
        yield from _check(sub, f"{path}.properties.{name}")
    for name, sub in schema.get("$defs", {}).items():
        yield from _check(sub, f"{path}.$defs.{name}")
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            yield from _check(schema[key], f"{path}.{key}")
    for key in ("anyOf", "oneOf", "allOf"):
        for i, sub in enumerate(schema.get(key, [])):
            yield from _check(sub, f"{path}.{key}[{i}]")


def _check(schema: Any, path: str) -> Iterator[str]:
    if isinstance(schema, dict) and not TYPED & schema.keys():
        yield path
    yield from _untyped(schema, path)


def _toolsets() -> list[FunctionToolset]:
    """Every `FunctionToolset` an agent module defines."""
    found: dict[int, FunctionToolset] = {}
    for info in pkgutil.iter_modules(agent_package.__path__):
        module = importlib.import_module(f"{agent_package.__name__}.{info.name}")
        for value in vars(module).values():
            if isinstance(value, FunctionToolset):
                found[id(value)] = value
    return list(found.values())


def test_the_scan_finds_the_study_and_subagent_toolsets() -> None:
    ids = {toolset.id for toolset in _toolsets()}

    assert {"study", "exec", "subagents"} <= ids
    assert len(ids) > len({"study", "exec", "subagents"})


@pytest.mark.parametrize("toolset", _toolsets(), ids=lambda t: str(t.id))
def test_every_tool_parameter_names_its_type(toolset: FunctionToolset) -> None:
    untyped = [
        f"{name}{path}"
        for name, tool in toolset.tools.items()
        for path in _untyped(tool.tool_def.parameters_json_schema, "")
    ]

    assert untyped == []


async def test_a_study_turn_sends_only_typed_tool_schemas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(exec_turn(skills=["study"]))

    tools = [*infos[0].function_tools, *infos[0].output_tools]
    assert {"settle_spec", "write_bundle", "ask"} <= {t.name for t in tools}
    untyped = [
        f"{tool.name}{path}"
        for tool in tools
        for path in _untyped(tool.parameters_json_schema, "")
    ]
    assert untyped == []
