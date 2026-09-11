"""The plot tool: the turn's only way to produce a figure.

One tool, `plot`, dispatches the nested plotter agent (`agent.plotter`) on
one request and hands back its outcome. The dispatch names every network
the figure reads: one of the session's runs (by id) or a network file in
the project directory. Visible once a bundle submission has settled, the
first moment a network exists to draw.
"""

import re
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.plotter import PlotFailure, run_plotter

plot_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


async def _plot_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the plot tool until a submission has settled: nothing to draw before."""
    project = ctx.deps.project
    return tool_def if project is not None and project.stage == "post-oracle" else None


def figure_source(ref: str, label: str | None = None) -> dict[str, Any]:
    """The `FigureSource` dict the render back-channel expects.

    A run id (a UUID) names one of the session's runs, anything else a
    workdir-relative network file; a run id can never be a relative path,
    so the split is exact.
    """
    source: dict[str, Any] = (
        {"kind": "run", "run_id": ref}
        if _UUID_RE.match(ref)
        else {"kind": "network", "path": ref}
    )
    if label:
        source["label"] = label
    return source


async def plot_impl(  # noqa: PLR0913 the tool's full parameter set
    deps: TurnDeps,
    *,
    request: str,
    sources: list[str],
    reference: str | None,
    labels: list[str] | None,
    nearest_card: str | None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch the plotter for one figure, returning its outcome as a dict."""
    if deps.model is None:
        return {"error": "No model is configured for this turn's plotter."}
    if not sources:
        return {"error": "sources is empty: name at least one run id or network file."}
    if labels is not None and len(labels) != len(sources):
        return {"error": f"{len(labels)} labels for {len(sources)} sources."}
    if reference is not None and len(sources) > 1:
        return {
            "error": "reference only applies to a single source; a comparison "
            "across several sources takes the first as its reference."
        }
    figure_sources = [
        figure_source(ref, labels[i] if labels else None)
        for i, ref in enumerate(sources)
    ]
    figure_reference = figure_source(reference) if reference is not None else None
    outcome = await run_plotter(
        deps,
        request=request,
        sources=figure_sources,
        reference=figure_reference,
        nearest_card=nearest_card,
        usage=usage,
        parent_id=parent_id,
    )
    if isinstance(outcome, PlotFailure):
        return {"error": outcome.error}
    # PlotOutcome carries no media_type or name, the two fields the outer
    # turn's figure part needs to render inline instead of in an iframe.
    # Cards render png, and the plot_id doubles as the figure's display name.
    return outcome.model_dump() | {"media_type": "image/png", "name": outcome.plot_id}


@plot_toolset.tool(prepare=_plot_enabled)
async def plot(
    ctx: RunContext[TurnDeps],
    request: str,
    sources: list[str],
    reference: str | None = None,
    labels: list[str] | None = None,
    nearest_card: str | None = None,
) -> dict[str, Any]:
    """Render one figure from the plot card library. One call, one figure.

    Describe the figure in your own words in `request`. `sources` are run
    ids from the resume messages, or workdir-relative network files. One
    entry renders a single-network card on that run's own network; two or
    more render a comparison card across them, the first being the
    reference every delta is measured against. `reference` adds one network
    (a run id or a file) a single-network card compares against; omit it
    for a plain figure. `labels` names the bars of a comparison, defaulting
    to the scenario names. Pass `nearest_card` only when a prior dispatch
    already named one and this call is retrying the same request.

    Returns a PlotOutcome-shaped dict (figure_id, interactive_id, caption,
    numbers, params) on success, or {"error": ...} when no card fit.
    """
    return await plot_impl(
        ctx.deps,
        request=request,
        sources=sources,
        reference=reference,
        labels=labels,
        nearest_card=nearest_card,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
