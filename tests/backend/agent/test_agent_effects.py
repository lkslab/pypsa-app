"""Tool effects ride in pydantic-ai tool metadata, declared once at registration."""

from typing import Any

import pytest
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, FunctionToolset
from pydantic_ai.toolsets.wrapper import WrapperToolset

from pypsa_app.backend.agent import effects, primary, subagents
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.schemas.agent import ChartPart


def _probe_toolset() -> FunctionToolset[Any]:
    toolset: FunctionToolset[Any] = FunctionToolset(id="probe")

    @effects.tool(toolset, touches=frozenset({"runs", "session"}), part=ChartPart)
    async def probe() -> str:
        return ""

    return toolset


def test_registration_writes_effects_into_tool_metadata() -> None:
    tool_def = _probe_toolset().tools["probe"].tool_def
    assert tool_def.metadata == {"touches": ["runs", "session"], "part": "chart"}


def test_of_reads_the_declared_effects() -> None:
    tool_def = _probe_toolset().tools["probe"].tool_def
    assert effects.of(tool_def) == Effects(("runs", "session"), ChartPart)


def test_of_raises_on_a_definition_without_metadata() -> None:
    toolset: FunctionToolset[Any] = FunctionToolset()

    async def bare() -> str:
        return ""

    toolset.add_function(bare)
    with pytest.raises(RuntimeError, match="bare"):
        effects.of(toolset.tools["bare"].tool_def)


def _function_toolsets(toolset: AbstractToolset[Any]) -> list[FunctionToolset[Any]]:
    if isinstance(toolset, FunctionToolset):
        return [toolset]
    if isinstance(toolset, WrapperToolset):
        return _function_toolsets(toolset.wrapped)
    if isinstance(toolset, CombinedToolset):
        return [f for t in toolset.toolsets for f in _function_toolsets(t)]
    msg = f"unrecognised toolset type {type(toolset).__name__}"
    raise AssertionError(msg)


def test_every_registered_tool_declares_effects() -> None:
    roots = [
        *primary.agent.toolsets,
        *(t for spec in subagents.REGISTRY.values() for t in spec.agent.toolsets),
    ]
    found = [f for t in roots for f in _function_toolsets(t)]
    assert found
    for toolset in found:
        assert toolset.id, "a FunctionToolset on an agent needs a non-empty id"
        for tool in toolset.tools.values():
            effects.of(tool.tool_def)


def test_chart_ref_part_is_a_registered_part_kind() -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart

    assert effects._PARTS["chart-ref"] is ChartRefPart


def test_the_report_listing_and_creating_tools_declare_their_effects() -> None:
    from pypsa_app.backend.agent.reports_tools import toolset
    from pypsa_app.backend.schemas.agent import ReportRefPart

    listing = effects.of(toolset.tools["list_reports"].tool_def)
    assert listing == Effects((), None)
    creating = effects.of(toolset.tools["create_report"].tool_def)
    assert set(creating.touches) == {"reports", "project-contents"}
    assert creating.part is ReportRefPart
