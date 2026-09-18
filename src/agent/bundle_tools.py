"""The submit_bundle tool, the turn's only way to run a verified bundle.

The tool takes no parameters. Model, variant and every input the run needs
come from the session's own `bundle.yaml` and `tracker.yaml`. Visible
whenever a study is active, the same gate as the other study-scoped
toolsets. When the turn also carries a knowledge config, the call fetches
the knowledge checkout first, because the gate resolves the bundle's cited
recipes off the same shared volume.
"""

from http import HTTPStatus
from typing import Any

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict
from agent.deps import headers as _headers
from agent.skills import study_active

bundle_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _bundle_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the bundle tool unless a study is active."""
    return tool_def if study_active(ctx.deps) else None


async def submit_bundle_impl(deps: TurnDeps) -> dict[str, Any]:
    """POST the session's bundle for execution, returning the created run.

    Halts the turn on success, since submission always arms a monitor over
    the freshly dispatched run, so the caller never polls it back.
    """
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/bundle/submit",
            headers=_headers(deps),
            json={},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not submit the bundle: {e}"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(back_channel_error(response))
    if response.is_success:
        body = json_dict(response)
        halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
        return body
    return {"error": back_channel_error(response)}


@bundle_toolset.tool(prepare=_bundle_enabled)
async def submit_bundle(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Submit the session's bundle.yaml for execution as a run.

    No parameters: the model and variant come from the bundle and the
    tracker's settled baseline, nothing to pass. The bundle must already pass
    the report, tracker and bundle checks, or this call fails. A 422 lists
    exactly what the referee still rejects, fix the named artifacts and call
    again. On success, report the run to the user and end the turn. The
    session resumes automatically once the run settles, with the verdict
    already applied, so never poll it.
    """
    return await submit_bundle_impl(ctx.deps)
