"""The check_specs tool, a read-only self-check over specs.yaml.

Thin wrapper over the artifacts check service, which judges specs.yaml;
`check_artifacts_impl` returns the verdict with a flat fix list. Visible to an
agent whose context-tree config names the `check` toolset: the study skill,
with a project, like the artifact tools.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.turn import Stage
from pypsa_app.backend.services.agent.session_view import artifact_check

check_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _check_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the self-check tool unless the turn has a project."""
    return tool_def if ctx.deps.project is not None else None


def fail_lines(verdict: dict[str, Any]) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings. Shared with
    the Runner's preview, which reads the gate's findings the same way."""
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict.get("findings", [])
        if finding.get("level") == "fail"
    ]


async def check_artifacts_impl(deps: TurnDeps, stage: Stage) -> dict[str, Any]:
    """Run the specs check at stage, with the oracle runs' prefixes post-oracle."""
    try:
        checked = await calls.call(
            deps,
            lambda db, _access: artifact_check(db, calls.session_of(db, deps), stage),
            action="check_artifacts",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = checked.model_dump(mode="json")
    body["fix"] = fail_lines(body["specs"])
    return body


async def check_specs_impl(deps: TurnDeps, stage: Stage) -> dict[str, Any]:
    """The specs' verdict at stage, with its own fix list."""
    body = await check_artifacts_impl(deps, stage)
    if "error" in body:
        return body
    specs = body["specs"]
    return {"stage": body["stage"], "specs": specs, "fix": fail_lines(specs)}


@effects.tool(check_toolset, touches=frozenset(), prepare=_check_enabled)
async def check_specs(
    ctx: RunContext[TurnDeps], stage: Stage | None = None
) -> dict[str, Any]:
    """Check specs.yaml against the referee's contract. Read-only.

    Defaults to the session's current stage; pass one to look ahead. Returns
    the verdict plus a fix list of every '[FAIL] code: msg' line. Work down
    that list before moving on.
    """
    if stage is None:
        project = ctx.deps.project
        stage = project.stage if project is not None else "scoping"
    return await check_specs_impl(ctx.deps, stage)
