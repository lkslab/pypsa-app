"""The plot tool: the turn's only way to produce a figure.

One tool, `plot`, dispatches the nested plotter agent (`agent.plotter`) on
one request and hands back its outcome. Visible whenever the turn has a
project, same gate as the other project-scoped toolsets. When the turn also
carries a knowledge config, the call fetches the knowledge checkout first,
since the backend's baseline resolution reads config variants off the same
shared volume.
"""

from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.knowledge import Model as ModelName
from agent.knowledge_tools import ensure_root
from agent.plotter import PlotFailure, run_plotter

plot_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _plot_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the plot tool until the study is past scoping."""
    project = ctx.deps.project
    return tool_def if project is not None and project.stage != "scoping" else None


def _figure_source(
    source: str,
    network_path: str | None,
    model: str,
    variant: str,
    run_id: str | None,
) -> dict[str, Any]:
    """The `FigureSource` dict the render back-channel expects."""
    if source == "baseline":
        return {"kind": "baseline", "model": model, "variant": variant}
    figure_source: dict[str, Any] = {"kind": "network", "path": network_path}
    if run_id is not None:
        figure_source["run_id"] = run_id
    return figure_source


async def plot_impl(  # noqa: PLR0913 the tool's full parameter set
    deps: TurnDeps,
    *,
    request: str,
    source: str,
    network_path: str | None,
    model: str,
    variant: str,
    reference: str,
    nearest_card: str | None,
    usage: RunUsage,
    run_id: str | None = None,
    parent_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch the plotter for one figure, returning its outcome as a dict."""
    if deps.model is None:
        return {"error": "No model is configured for this turn's plotter."}
    if source == "network" and network_path is None:
        return {"error": "network_path is required when source is 'network'."}
    if deps.knowledge is not None:
        await ensure_root(deps)
    figure_source = _figure_source(source, network_path, model, variant, run_id)
    outcome = await run_plotter(
        deps,
        request=request,
        source=figure_source,
        reference=reference,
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
async def plot(  # noqa: PLR0913, PLR0917 the tool's full parameter set, exposed to the model
    ctx: RunContext[TurnDeps],
    request: str,
    source: Literal["baseline", "network"] = "baseline",
    network_path: str | None = None,
    model: ModelName = "pypsa-eur",
    variant: str = "config.yaml",
    reference: Literal["auto", "none"] = "auto",
    nearest_card: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Render one figure from the plot card library. One call, one figure.

    Describe the figure in your own words in `request`. `source` picks what
    network it renders: the project's baseline run (default) or a network
    file at `network_path`. `reference` adds the baseline as a comparison
    when the source is a network. Pass "none" to disable it. Pass
    `nearest_card` only when a prior dispatch already named one and this
    call is retrying the same request. Pass `run_id` from the run's resume
    message when plotting that run's own results, so the figure records
    which run produced it.

    Returns a PlotOutcome-shaped dict (figure_id, interactive_id, caption,
    numbers, params) on success, or {"error": ...} when no card fit.
    """
    return await plot_impl(
        ctx.deps,
        request=request,
        source=source,
        network_path=network_path,
        model=model,
        variant=variant,
        reference=reference,
        nearest_card=nearest_card,
        usage=ctx.usage,
        run_id=run_id,
        parent_id=ctx.tool_call_id,
    )
