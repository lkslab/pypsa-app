"""The check_artifacts tool, a read-only self-check over specs.yaml.

Thin wrapper over the artifacts/check back-channel. Visible only to an
agent whose context-tree config names the `check` toolset (today just
study), gated through `tools.TOOLSETS`'s `_visible` filter alone, the same
as the artifact and bundle tools. Returns a flat fix list built from the
specs verdict's FAIL findings.
"""

from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import BackChannelError, error_result, send
from agent.deps import TurnDeps, json_dict

check_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

Stage = Literal["scoping", "pre-bundle", "post-oracle"]


def _fail_lines(verdict: dict[str, Any]) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict.get("findings", [])
        if finding.get("level") == "fail"
    ]


async def check_artifacts_impl(deps: TurnDeps, stage: Stage) -> dict[str, Any]:
    """Run the specs check at stage through the back-channel."""
    try:
        response = await send(deps, "GET", "/artifacts/check", params={"stage": stage})
    except BackChannelError as e:
        return await error_result(deps, e)
    body = json_dict(response)
    body["fix"] = _fail_lines(body["specs"])
    return body


@check_toolset.tool
async def check_artifacts(
    ctx: RunContext[TurnDeps], stage: Stage = "scoping"
) -> dict[str, Any]:
    """Check specs.yaml against the referee's contract. Read-only.

    Run at scoping after editing specs.yaml, at pre-bundle before
    submit_bundle, and at post-oracle before presenting results to the user.
    Returns the specs verdict plus a fix list of every '[FAIL] code: msg'
    line in it. Work down that list before moving on.
    """
    return await check_artifacts_impl(ctx.deps, stage)
