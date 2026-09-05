"""The check_artifacts tool: a read-only self-check over report.md and tracker.yaml.

Thin wrapper over the artifacts/check back-channel (task 4). Visibility is
gated on the session having a project, the same gate as the artifact and
bundle tools. The tool never writes anything, it only runs both checks at a
named stage and hands the model a flat fix list built from either verdict's
FAIL findings, so it has one list to work down instead of two verdict shapes.
"""

from typing import Any, Literal

import httpx
from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, back_channel_error
from agent.deps import headers as _headers

check_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

Stage = Literal["scoping", "pre-bundle", "post-oracle"]


async def _check_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the self-check tool unless the turn has a project."""
    return tool_def if ctx.deps.project is not None else None


def _fail_lines(verdict: dict[str, Any]) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict.get("findings", [])
        if finding.get("level") == "fail"
    ]


async def check_artifacts_impl(deps: TurnDeps, stage: Stage) -> dict[str, Any]:
    """Run the report and tracker checks at stage through the back-channel."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/artifacts/check",
            headers=_headers(deps),
            params={"stage": stage},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not check artifacts: {e}"}
    if not response.is_success:
        return {"error": back_channel_error(response)}
    body: dict[str, Any] = response.json()
    body["fix"] = _fail_lines(body["report"]) + _fail_lines(body["tracker"])
    return body


@check_toolset.tool(prepare=_check_enabled)
async def check_artifacts(
    ctx: RunContext[TurnDeps], stage: Stage = "scoping"
) -> dict[str, Any]:
    """Check report.md and tracker.yaml against the referee's contract. Read-only.

    Run at scoping after editing either artifact, at pre-bundle before
    submit_bundle, and at post-oracle before presenting results to the user
    (it checks that a Results figure cites the run). Returns both verdicts
    plus a fix list of every '[FAIL] code: msg' line from either one; work
    down that list before moving on.
    """
    return await check_artifacts_impl(ctx.deps, stage)
