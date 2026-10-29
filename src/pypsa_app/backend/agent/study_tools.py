"""The `study` toolset: typed tools over the session's open study row.

Thin wrappers over `services/study`. `settle_spec` and `drop_spec` edit the
specs one agreement at a time, `write_bundle` stores the whole structured
bundle and returns the gate's verdict, `check_study` reruns every check, and
`submit_bundle` and `close_study` run and end the study. Refusals come back as
`{"error": ...}` results.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.project_dir import bundle_ready, results_ready
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.skills import close_study_for_run
from pypsa_app.backend.services.study import edit

study_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


def _fail_lines(verdict: dict[str, Any] | None) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    if verdict is None:
        return []
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict["findings"]
        if finding["level"] == "fail"
    ]


async def settle_spec_impl(
    deps: TurnDeps, key: str, value: Any, why: str
) -> dict[str, Any]:
    """Settle one specs key."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: edit.settle_spec(
                db, access, calls.session_of(db, deps), key, value, why
            ),
            action="settle_spec",
        ),
    )


async def drop_spec_impl(deps: TurnDeps, key: str) -> dict[str, Any]:
    """Retract one settled specs key."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: edit.drop_spec(
                db, access, calls.session_of(db, deps), key
            ),
            action="drop_spec",
        ),
    )


async def write_bundle_impl(deps: TurnDeps, bundle: Bundle) -> dict[str, Any]:
    """Store the bundle draft and return its verdict."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: edit.write_bundle(
                db, access, calls.session_of(db, deps), bundle
            ),
            action="write_bundle",
        ),
    )


async def check_study_impl(deps: TurnDeps) -> dict[str, Any]:
    """Run every check at the study's current stage, plus the flat fix list."""
    try:
        checked = await calls.call(
            deps,
            lambda db, _access: edit.check_study(db, calls.session_of(db, deps)),
            action="check_study",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = checked.model_dump(mode="json")
    body["fix"] = [*_fail_lines(body["specs"]), *_fail_lines(body["bundle"])]
    return body


async def submit_bundle_impl(deps: TurnDeps) -> dict[str, Any]:
    """Submit the study's bundle, halting the turn on the monitor it arms."""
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


async def close_study_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """Close the study over the run, which drops the study skill."""
    try:
        await calls.call(
            deps,
            lambda db, access: close_study_for_run(
                db,
                access,
                calls.session_of(db, deps),
                calls.uuid_arg(run_id, "run_id"),
            ),
            action="close_study",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    return {"closed": True, "run_id": run_id}


@effects.tool(study_toolset, touches=frozenset())
async def settle_spec(
    ctx: RunContext[TurnDeps], key: str, value: Any, why: str
) -> dict[str, Any]:
    """Settle one specs key the turn the user confirms it.

    `value` is the agreed value in the key's own shape, `why` the one-line
    reason. A key outside the vocabulary or a value of the wrong shape is
    refused with the [FAIL] lines. Returns the stage after the write, every
    settled entry and the specs verdict at that stage: fix every [FAIL]
    finding, [WARN] findings are advisory. Settling a key again replaces it.
    """
    return await settle_spec_impl(ctx.deps, key, value, why)


@effects.tool(study_toolset, touches=frozenset())
async def drop_spec(ctx: RunContext[TurnDeps], key: str) -> dict[str, Any]:
    """Retract a settled specs key the user takes back. Refused for a key that
    is not settled. Returns the same result as settle_spec."""
    return await drop_spec_impl(ctx.deps, key)


@effects.tool(study_toolset, touches=frozenset())
async def write_bundle(ctx: RunContext[TurnDeps], bundle: Bundle) -> dict[str, Any]:
    """Write the whole bundle the study will run, replacing any earlier draft.

    Returns a verdict of pass/warn/fail/skip findings. Any [FAIL] finding must
    be fixed before moving on. The draft persists even when the verdict fails,
    so fix it with a follow-up write_bundle of the whole bundle.
    """
    return await write_bundle_impl(ctx.deps, bundle)


@effects.tool(study_toolset, touches=frozenset())
async def check_study(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Rerun every check on the study. Read-only.

    The checks run at the study's current stage, which the result names. It
    returns the specs verdict, the bundle verdict once a bundle is written,
    `passed`, and a `fix` list of every '[FAIL] code: msg' line in both. Work
    down that list before moving on.
    """
    return await check_study_impl(ctx.deps)


@effects.tool(
    study_toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
    prepare=bundle_ready,
)
async def submit_bundle(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Submit the study's written bundle for execution as a run.

    No parameters: the model and every input come from the study. The bundle
    must already pass every check, or this call fails. A 422 lists exactly what
    is still rejected: fix it and call again. On success, report the run to the
    user and end the turn. The session resumes automatically once the run
    settles, with the verdict already applied, so never poll it.
    """
    return await submit_bundle_impl(ctx.deps)


@effects.tool(study_toolset, touches=frozenset(), prepare=results_ready)
async def close_study(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """End the study over a run that settled pass, once its solved network is
    a ready record.

    A refusal names what is missing: fix it and call again. Once closed, the
    study skill no longer applies to the session.
    """
    return await close_study_impl(ctx.deps, run_id)
