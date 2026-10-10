"""The submit_bundle and close_study tools, the turn's way to run a verified
bundle and to end the study over its results.

`submit_bundle` takes no parameters. Model, variant and every input the run needs
come from the session's own `bundle.yaml` and `specs.yaml`. Visible only
to an agent whose context-tree config names the `bundle` toolset (today
just study), gated through `tools.TOOLSETS`'s `_visible` filter alone, the
same as the other study-scoped toolsets. When the turn also carries a
knowledge config, the call fetches the knowledge checkout first, because
the gate resolves the bundle's cited cards off the same shared volume.
`close_study` shows only at post-oracle, once the run's solved network path
is in specs.yaml.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, error_result, project_path, send
from agent.deps import TurnDeps, halt_turn, json_dict
from agent.project_dir import bundle_ready, results_ready

bundle_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def submit_bundle_impl(deps: TurnDeps) -> dict[str, Any]:
    """POST the session's bundle for execution, returning the created run.

    Halts the turn on success, since submission always arms a monitor over
    the freshly dispatched run, so the caller never polls it back.
    """
    try:
        body = json_dict(await send(deps, "POST", "/agent/bundle/submit", json={}))
    except BackChannelError as e:
        return await error_result(deps, e)
    halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


@bundle_toolset.tool(prepare=bundle_ready)
async def submit_bundle(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Submit the session's bundle.yaml for execution as a run.

    No parameters: the model comes from the bundle, nothing to pass. The
    bundle must already pass the specs and bundle checks, or this
    call fails. A 422 lists exactly what the referee still rejects, fix the
    named artifacts and call again. On success, report the run to the user
    and end the turn. The session resumes automatically once the run settles,
    with the verdict already applied, so never poll it.
    """
    return await submit_bundle_impl(ctx.deps)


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
    """End the study once its results are in.

    Call it after appending the run id to specs.yaml's runs key and writing
    the solved output's record path (the `path` list_networks shows) into
    `solved_network`. A refusal names what specs.yaml still lacks; fix it and
    call again. Once closed, the study skill no longer applies to the session.
    """
    return await close_study_impl(ctx.deps, run_id)
