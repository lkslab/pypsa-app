"""The check_artifacts tool, a read-only self-check over specs.yaml.

Thin wrapper over the artifacts/check back-channel. Visible only to an
agent whose context-tree config names the `check` toolset (today just
study), gated through `tools.TOOLSETS`'s `_visible` filter alone, the same
as the artifact and bundle tools. Returns a flat fix list built from the
specs verdict's FAIL findings.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent.back_channel import BackChannelError, error_result, send
from pypsa_app.backend.agent.deps import TurnDeps, json_dict

check_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


def _fail_lines(verdict: dict[str, Any]) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict.get("findings", [])
        if finding.get("level") == "fail"
    ]


async def check_artifacts_impl(deps: TurnDeps) -> dict[str, Any]:
    """Run the specs check at the session's current stage through the back-channel."""
    try:
        response = await send(deps, "GET", "/agent/artifacts/check")
    except BackChannelError as e:
        return await error_result(deps, e)
    body = json_dict(response)
    body["fix"] = _fail_lines(body["specs"])
    return body


@check_toolset.tool
async def check_artifacts(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Check specs.yaml against the referee's contract. Read-only.

    The check runs at the session's current stage, which the result names.
    Returns the specs verdict plus a fix list of every '[FAIL] code: msg'
    line in it. Work down that list before moving on.
    """
    return await check_artifacts_impl(ctx.deps)
