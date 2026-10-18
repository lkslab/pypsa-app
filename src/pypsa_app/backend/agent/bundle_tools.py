"""The submit_bundle and close_study tools, the turn's way to run a verified
bundle and to end the study over its results.

`submit_bundle` takes no parameters, every input comes from the session's own
`bundle.yaml` and `specs.yaml`. It shows from the pre-bundle stage on
(`bundle_ready`), `close_study` once `results_ready`.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.project_dir import bundle_ready, results_ready
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.skills import close_study_for_run

bundle_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def submit_bundle_impl(deps: TurnDeps) -> dict[str, Any]:
    """Submit the session's bundle, halting the turn on the monitor it arms."""
    try:
        submitted = await calls.acall(
            deps,
            lambda db, access: turn_actions.submit_session_bundle(
                db, access, calls.session_of(db, deps), backend=None
            ),
            action="submit_bundle",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = submitted.model_dump(mode="json")
    halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


@effects.tool(
    bundle_toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
    prepare=bundle_ready,
)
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
    """Close the study over the run, which drops the study skill."""
    try:
        await calls.call(
            deps,
            lambda db, access: close_study_for_run(
                db, access, calls.uuid_arg(run_id, "run_id")
            ),
            action="close_study",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    return {"closed": True, "run_id": run_id}


@effects.tool(bundle_toolset, touches=frozenset(), prepare=results_ready)
async def close_study(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """End the study once its results are in.

    Call it after appending the run id to specs.yaml's runs key and writing
    the solved output's record path (the `path` list_networks shows) into
    `solved_network`. A refusal names what specs.yaml still lacks; fix it and
    call again. Once closed, the study skill no longer applies to the session.
    """
    return await close_study_impl(ctx.deps, run_id)
