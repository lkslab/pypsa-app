"""The submit_bundle and close_study tools, the turn's way to run a verified
bundle and to end the study over its results.

The model, the study frame and every scenario the runs need come from the
session's own `bundle.yaml` and `specs.yaml`; the only parameter is the
compute backend. Visible to an agent whose context-tree config names the
`bundle` toolset (the study skill), once the study has reached pre-bundle.
`close_study` is gated by `results_ready`: under the study it shows only at
post-oracle, the failure path -- a submission whose every scenario passed
closes the study itself (`services/agent/handover.py`).
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, error_result, project_path, send
from agent.deps import TurnDeps, halt_turn, json_dict
from agent.project_dir import bundle_ready, results_ready

bundle_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def submit_bundle_impl(
    deps: TurnDeps, backend: str | None = None
) -> dict[str, Any]:
    """POST the session's bundle for execution, returning the created runs."""
    try:
        body = json_dict(
            await send(deps, "POST", "/agent/bundle/submit", json={"backend": backend})
        )
    except BackChannelError as e:
        return await error_result(deps, e)
    if body.get("monitor_id") is not None:
        halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


@bundle_toolset.tool(prepare=bundle_ready)
async def submit_bundle(
    ctx: RunContext[TurnDeps], backend: str | None = None
) -> dict[str, Any]:
    """Submit the session's bundle.yaml for execution, one run carrying every scenario.

    The model, the frame and every scenario come from bundle.yaml and
    specs.yaml. `backend` names one of the user's compute backends; left
    out, the default one runs it. The bundle must already
    pass the specs and bundle checks, or this call fails. A 422 lists
    exactly what the referee still rejects, fix the named artifacts and call
    again. On success, report the run and its scenarios to the user and end
    the turn. The session resumes automatically when the run settles, with
    every scenario's verdict already applied, so never poll it.
    """
    return await submit_bundle_impl(ctx.deps, backend)


async def close_study_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """POST the run id to close the study, which drops the study skill."""
    try:
        await send(
            deps,
            "POST",
            project_path(deps, "/close-study"),
            json={"run_id": run_id},
        )
    except BackChannelError as e:
        return await error_result(deps, e)
    return {"closed": True, "run_id": run_id}


@bundle_toolset.tool(prepare=results_ready)
async def close_study(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """End the study over a completed run's results when it will not auto-close.

    A submission whose every scenario passed closes the study by itself; call
    this only to settle for a partial result the user accepts. First write the
    chosen solved output's record path (the `path` list_networks shows) into
    specs.yaml's `solved_network`. A refusal names what specs.yaml still
    lacks; fix it and call again. Once closed, the study skill no longer
    applies to the session.
    """
    return await close_study_impl(ctx.deps, run_id)
