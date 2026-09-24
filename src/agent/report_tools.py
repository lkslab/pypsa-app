"""The compile_report tool: the consultant's one way to get report.md written.

Dispatches the nested report writer (`agent.report_writer`) with a brief
and hands the outer model its typed summary. Visible whenever the turn has
a project, at every stage: the user may ask for the write-up at any point,
and the referee judges what lands at the stage the study is in. The
consultant itself never writes report.md.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.report_writer import run_report_writer

report_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


async def _report_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the dispatch unless the turn has a project."""
    return tool_def if ctx.deps.project is not None else None


@report_toolset.tool(prepare=_report_enabled)
async def compile_report(ctx: RunContext[TurnDeps], brief: str) -> dict[str, Any]:
    """Have the report writer write or update report.md. Only when the user asks.

    A nested writer reads the project's networks, specs.yaml where it holds
    keys and the session's figures, writes the report from them and from
    your brief, works down the referee's verdict, and returns
    sections_written, figures_embedded, gaps, open_findings and a
    plain_summary to relay. Never dispatch it on your own initiative: the
    user asks for the report, a draft or an update.

    Args:
        brief: What the user wants in the report and what the conversation
            settled: the question in their words, the decision behind it,
            which networks the charts were drawn on, the headline numbers
            the analysts returned, agreed policy facts (with the item's
            name, source_url, table and record_id when you have them). A
            session the user brought a network to has an empty specs, so
            the brief is the record.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_report_writer(
        ctx.deps, brief=brief, usage=ctx.usage, parent_id=ctx.tool_call_id
    )
    return outcome.model_dump()
