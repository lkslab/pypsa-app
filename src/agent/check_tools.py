"""The check_tracker tool, a read-only self-check over tracker.yaml.

Thin wrapper over the artifacts/check back-channel, which judges both
report.md and tracker.yaml; `check_artifacts_impl` returns both verdicts
with one flat fix list, `check_tracker` hands the consultant the tracker's
share alone, since report.md is the report writer's and its findings are
not the consultant's to fix. Visibility is gated on the session having a
project with the study skill active, the same gate as the artifact and
bundle tools.
"""

from typing import Any

import httpx
from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, back_channel_error
from agent.deps import headers as _headers
from agent.schemas import Stage
from agent.skills import study_active

check_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _check_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the self-check tool unless the turn has a project with the study
    skill active."""
    deps = ctx.deps
    return tool_def if deps.project is not None and study_active(deps) else None


def fail_lines(verdict: dict[str, Any]) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings. Shared with
    the Runner's preview, which reads the gate's findings the same way."""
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
    body["fix"] = fail_lines(body["report"]) + fail_lines(body["tracker"])
    return body


async def check_tracker_impl(deps: TurnDeps, stage: Stage) -> dict[str, Any]:
    """The tracker's verdict at stage, with its own fix list."""
    body = await check_artifacts_impl(deps, stage)
    if "error" in body:
        return body
    tracker = body["tracker"]
    return {"stage": body["stage"], "tracker": tracker, "fix": fail_lines(tracker)}


@check_toolset.tool(prepare=_check_enabled)
async def check_tracker(
    ctx: RunContext[TurnDeps], stage: Stage | None = None
) -> dict[str, Any]:
    """Check tracker.yaml against the referee's contract. Read-only.

    Defaults to the session's current stage; pass one to look ahead. Returns
    the verdict plus a fix list of every '[FAIL] code: msg' line. Work down
    that list before moving on.
    """
    if stage is None:
        project = ctx.deps.project
        stage = project.stage if project is not None else "scoping"
    return await check_tracker_impl(ctx.deps, stage)
