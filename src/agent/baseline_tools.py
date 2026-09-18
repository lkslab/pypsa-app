"""Tools over the baseline back-channel: list, ensure and read baseline runs.

Thin wrappers over the three baseline routes (task 3). The baseline is the
project's status-quo run for a model and config variant: solved once, then
reused by every figure that compares against it. `ensure_baseline` finds or
dispatches it and returns immediately, `get_baseline` reads its current status
without dispatching anything.

Visible whenever a study is active, same gate as the artifact tools.
"""

from http import HTTPStatus
from typing import Any

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict
from agent.deps import headers as _headers
from agent.knowledge import Model
from agent.skills import study_active

baseline_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _baseline_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the baseline tools unless a study is active."""
    return tool_def if study_active(ctx.deps) else None


async def list_baseline_variants_impl(deps: TurnDeps, model: Model) -> dict[str, Any]:
    """The model's config variant names, default variant first."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/baseline/variants",
            headers=_headers(deps),
            params={"model": model},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not list baseline variants: {e}"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(back_channel_error(response))
    if response.is_success:
        return json_dict(response)
    return {"error": back_channel_error(response)}


async def ensure_baseline_impl(
    deps: TurnDeps, model: Model, variant: str
) -> dict[str, Any]:
    """Find or dispatch the project's baseline run for a model and variant.

    Halts the turn when the found or dispatched run is not ready yet: the
    route only arms a monitor over a living run, so a `monitor_id` on the
    response is exactly the condition to wait on rather than report and move
    on. A terminal, failed run comes back `ready: false` with no monitor to
    halt on, so the model sees the failure this same turn instead of being
    stranded.
    """
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/baseline",
            headers=_headers(deps),
            json={"model": model, "variant": variant},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not ensure the baseline: {e}"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(back_channel_error(response))
    if response.is_success:
        body = json_dict(response)
        monitor_id = body.get("monitor_id")
        if not body.get("ready", False) and monitor_id is not None:
            halt_turn(deps, f"monitor {monitor_id} armed on run {body['name']}")
        return body
    return {"error": back_channel_error(response)}


async def get_baseline_impl(
    deps: TurnDeps, model: Model, variant: str
) -> dict[str, Any]:
    """The project's current baseline status, without dispatching a run.

    Halts the turn when the run is not ready and `deps.monitors` already
    watches it (armed by an earlier `ensure_baseline` call), so a repeat
    status check never turns into a poll loop.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/baseline",
            headers=_headers(deps),
            params={"model": model, "variant": variant},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not read the baseline: {e}"}
    if response.status_code == HTTPStatus.NOT_FOUND:
        return {"ready": False, "status": "absent"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(back_channel_error(response))
    if response.is_success:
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
    return {"error": back_channel_error(response)}


@baseline_toolset.tool(prepare=_baseline_enabled)
async def list_baseline_variants(
    ctx: RunContext[TurnDeps], model: Model = "pypsa-eur"
) -> dict[str, Any]:
    """List the config variant names available for a model's baseline.

    The default variant, config.yaml, comes first.
    """
    return await list_baseline_variants_impl(ctx.deps, model)


@baseline_toolset.tool(prepare=_baseline_enabled)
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


@baseline_toolset.tool(prepare=_baseline_enabled)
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
