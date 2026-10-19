"""The check_artifacts tool, a read-only self-check over specs.yaml.

Thin wrapper over the artifacts check service, returning a flat fix list built
from the specs verdict's FAIL findings.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.services.agent import artifacts

check_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


def _fail_lines(verdict: dict[str, Any]) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict.get("findings", [])
        if finding.get("level") == "fail"
    ]


async def check_artifacts_impl(deps: TurnDeps) -> dict[str, Any]:
    """Run the specs check at the session's current stage."""
    try:
        checked = await calls.call(
            deps,
            lambda db, _access: artifacts.check_artifacts(
                db, calls.session_of(db, deps)
            ),
            action="check_artifacts",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = checked.model_dump(mode="json")
    body["fix"] = _fail_lines(body["specs"])
    return body


@effects.tool(check_toolset, touches=frozenset())
async def check_artifacts(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Check specs.yaml against the referee's contract. Read-only.

    The check runs at the session's current stage, which the result names.
    Returns the specs verdict plus a fix list of every '[FAIL] code: msg'
    line in it. Work down that list before moving on.
    """
    return await check_artifacts_impl(ctx.deps)
