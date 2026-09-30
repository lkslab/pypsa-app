"""Tools over the baseline back-channel: list, ensure and read baseline runs.

Thin wrappers over the three baseline routes (task 3). The baseline is the
project's status-quo run for a model and config variant: solved once, then
reused by every figure that compares against it. `ensure_baseline` finds or
dispatches it and returns immediately, `get_baseline` reads its current status
without dispatching anything.

Visible only to an agent whose context-tree config names the `baseline`
toolset (today just study), gated through `tools.TOOLSETS`'s `_visible`
filter alone, same as the artifact tools.
"""

from http import HTTPStatus
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, back_channel, error_result, send
from agent.deps import TurnDeps, halt_turn, json_dict
from agent.knowledge import Model

baseline_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def list_baseline_variants_impl(deps: TurnDeps, model: Model) -> dict[str, Any]:
    """The model's config variant names, default variant first."""
    return await back_channel(
        deps, "GET", "/baseline/variants", params={"model": model}
    )


async def ensure_baseline_impl(
    deps: TurnDeps, model: Model, variant: str
) -> dict[str, Any]:
    """Find or dispatch the project's baseline run for a model and variant.

    Halts the turn when the run is not ready yet, since only a `monitor_id`
    in the response means there is something to wait on. A terminal, failed
    run comes back `ready: false` with no monitor, so the model sees the
    failure this same turn instead of being stranded.
    """
    body = await back_channel(
        deps, "POST", "/baseline", json={"model": model, "variant": variant}
    )
    monitor_id = body.get("monitor_id")
    if not body.get("ready", False) and monitor_id is not None:
        halt_turn(deps, f"monitor {monitor_id} armed on run {body['name']}")
    return body


async def get_baseline_impl(
    deps: TurnDeps, model: Model, variant: str
) -> dict[str, Any]:
    """The project's current baseline status, without dispatching a run.

    Halts the turn when the run is not ready and `deps.monitors` already
    watches it (armed by an earlier `ensure_baseline` call), so a repeat
    status check never turns into a poll loop.
    """
    try:
        response = await send(
            deps, "GET", "/baseline", params={"model": model, "variant": variant}
        )
    except BackChannelError as e:
        if e.status == HTTPStatus.NOT_FOUND:
            return {"ready": False, "status": "absent"}
        return await error_result(deps, e)
    body = json_dict(response)
    if not body.get("ready", False):
        armed = deps.monitors.armed if deps.monitors is not None else []
        watching = next(
            (
                m
                for m in armed
                if m.kind == "run" and m.subject_id == body.get("run_id")
            ),
            None,
        )
        if watching is not None:
            halt_turn(deps, f"monitor {watching.id} armed on run {watching.name}")
    return body


@baseline_toolset.tool
async def list_baseline_variants(
    ctx: RunContext[TurnDeps], model: Model = "pypsa-eur"
) -> dict[str, Any]:
    """List the config variant names available for a model's baseline.

    The default variant, config.yaml, comes first.
    """
    return await list_baseline_variants_impl(ctx.deps, model)


@baseline_toolset.tool
async def ensure_baseline(
    ctx: RunContext[TurnDeps],
    model: Model = "pypsa-eur",
    variant: str = "config.yaml",
) -> dict[str, Any]:
    """Find or dispatch the project's baseline run for a model and variant.

    Call this once per study, before the validation figures that compare
    against it. Returns immediately: a freshly dispatched baseline is still
    running, report that to the user and end the turn, the session resumes
    automatically once it settles. Never poll it in a loop.
    """
    return await ensure_baseline_impl(ctx.deps, model, variant)


@baseline_toolset.tool
async def get_baseline(
    ctx: RunContext[TurnDeps],
    model: Model = "pypsa-eur",
    variant: str = "config.yaml",
) -> dict[str, Any]:
    """Read the project's current baseline status, without dispatching a run.

    Returns {"ready": false, "status": "absent"} when no baseline run exists
    yet for this model and variant. Call ensure_baseline to create one.
    """
    return await get_baseline_impl(ctx.deps, model, variant)
