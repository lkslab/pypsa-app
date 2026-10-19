"""The submit_bundle and close_study tools, the turn's way to run a verified
bundle and to end the study over its results.

The model, the study frame and every scenario the runs need come from the
session's own `bundle.yaml` and `specs.yaml`; the only parameter is the
compute backend. Visible to an agent whose context-tree config names the
`bundle` toolset (the study skill), once the study has reached pre-bundle.
`close_study` is gated by `results_ready`: under the study it shows only at
post-oracle, the failure path -- a submission whose every scenario passed
closes the study itself (`services/agent/handover.py`).

A submit is three steps: the app stages the submission in its own dir
(`bundle_actions.stage_session_bundle`), the agent dry-runs that fold through its
executor on the hub (snakemake parses the staged rules and plans the DAG,
so a rule that would stop the run on the cluster stops here, with
snakemake's own words), and only then does the app dispatch it by index.
"""

from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.exec_tools import snakemake_impl
from pypsa_app.backend.agent.project_dir import bundle_ready, results_ready
from pypsa_app.backend.services.agent import bundle_actions
from pypsa_app.backend.services.agent.skills import close_study_for_run

bundle_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

# How much of a failed dry run the model reads.
TAIL_LINES = 40


def _submission_files(deps: TurnDeps, staged: dict[str, Any]) -> dict[str, str]:
    """The staged submission's files by workdir-relative path, read off the
    host, for an executor whose guest cannot see the app dir."""
    assert deps.project is not None  # noqa: S101 the caller checked
    root = Path(deps.project.workdir)
    run_dir = str(Path(staged["configfile"]).parent)
    rels = [
        staged["configfile"],
        staged["scenarios_file"],
        *(f"{run_dir}/{f['path']}" for f in staged.get("staged_files", [])),
    ]
    return {rel: (root / rel).read_text() for rel in rels}


def _tail(result: dict[str, Any]) -> str:
    text = "\n".join(
        part for part in (result.get("stdout"), result.get("stderr")) if part
    )
    return "\n".join(text.splitlines()[-TAIL_LINES:])


async def dry_run_submission(deps: TurnDeps, staged: dict[str, Any]) -> dict[str, Any]:
    """Dry-run a staged submission as the run would start it: `-n` over the
    folded config with the profile's own flags and every target. Returns
    {"status": "passed" | "skipped" | "failed", ...}."""
    if deps.exec_config is None or deps.project is None:
        return {"status": "skipped", "reason": "no exec runtime in this deployment"}
    try:
        files = _submission_files(deps, staged) if deps.executor.shadows_app_dir else {}
    except OSError as e:
        return {"status": "failed", "tail": f"could not read the staged files: {e}"}
    result = await snakemake_impl(
        deps,
        configfile=staged["configfile"],
        extra_args=list(staged.get("snakemake_args") or []),
        execute=False,
        trusted=True,
        stage=files or None,
    )
    if "error" in result:
        return {"status": "failed", "tail": str(result["error"])}
    if result.get("timed_out"):
        return {"status": "failed", "tail": "the dry run timed out\n" + _tail(result)}
    if result.get("exit_code") != 0:
        return {"status": "failed", "tail": _tail(result)}
    return {"status": "passed"}


async def submit_bundle_impl(
    deps: TurnDeps, backend: str | None = None
) -> dict[str, Any]:
    """Stage the session's bundle, dry-run the fold, then dispatch it,
    returning the created run."""
    try:
        staged = (
            await calls.call(
                deps,
                lambda db, access: bundle_actions.stage_session_bundle(
                    db,
                    access,
                    calls.session_of(db, deps),
                    deps.registry,
                    backend=backend,
                ),
                action="stage_bundle",
            )
        ).model_dump(mode="json")
    except CallError as e:
        return await calls.error_result(deps, e)
    index = staged["submission"]
    dry_run = await dry_run_submission(deps, staged)
    if dry_run["status"] == "failed":
        return {
            "error": (
                f"the submission's dry run failed (submission {index}), so it was "
                "not dispatched; snakemake's last lines follow. Fix the staged "
                "rule or config through compile_bundle and submit again:\n"
                f"{dry_run['tail']}"
            ),
            "submission": index,
        }
    try:
        body = (
            await calls.acall(
                deps,
                lambda db, access: bundle_actions.submit_session_bundle(
                    db,
                    access,
                    calls.session_of(db, deps),
                    deps.registry,
                    backend=backend,
                    submission=index,
                ),
                action="submit_bundle",
            )
        ).model_dump(mode="json")
    except CallError as e:
        return await calls.error_result(deps, e)
    body["dry_run"] = dry_run
    if body.get("monitor_id") is not None:
        halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


@effects.tool(
    bundle_toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
    prepare=bundle_ready,
)
async def submit_bundle(
    ctx: RunContext[TurnDeps], backend: str | None = None
) -> dict[str, Any]:
    """Submit the session's bundle.yaml for execution, one run carrying every scenario.

    The model, the frame and every scenario come from bundle.yaml and
    specs.yaml. `backend` names one of the user's compute backends; left
    out, the default one runs it. The bundle must already
    pass the specs and bundle checks, or this call fails. A 422 lists
    exactly what the referee still rejects, fix the named artifacts and call
    again. The staged submission is dry-run before it is dispatched: a
    failure returns snakemake's last lines and nothing runs, so hand them
    to compile_bundle as a fix and submit again. On success, report the run
    and its scenarios to the user and end the turn. The session resumes
    automatically when the run settles, with every scenario's verdict
    already applied, so never poll it.
    """
    return await submit_bundle_impl(ctx.deps, backend)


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
    """End the study over a completed run's results when it will not auto-close.

    A submission whose every scenario passed closes the study by itself; call
    this only to settle for a partial result the user accepts. First write the
    chosen solved output's record path (the `path` list_networks shows) into
    specs.yaml's `solved_network`. A refusal names what specs.yaml still
    lacks; fix it and call again. Once closed, the study skill no longer
    applies to the session.
    """
    return await close_study_impl(ctx.deps, run_id)
