"""Tools over the artifact back-channel: the consultant's tracker.yaml.

Thin wrappers over the three artifact routes. A write or edit call returns
the referee's verdict for the file the model just changed, a list of
pass/warn/fail/skip findings. Any finding at level fail ([FAIL]) must be
fixed before the artifact is considered done. Warn findings are advisory.

The consultant reads all three artifacts but writes only tracker.yaml:
bundle.yaml belongs to the Runner (`agent.runner`) and report.md to the
report writer (`agent.report_writer`), each reusing the `*_impl` functions
here on its one file. Visible whenever the turn has a project, independent
of exec being enabled, so artifacts work in server mode with code execution
off.
"""

from http import HTTPStatus
from typing import Any, Literal

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, json_dict
from agent.deps import headers as _headers

artifact_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

# The one artifact the consultant writes; bundle.yaml is the Runner's and
# report.md the report writer's.
WritableArtifact = Literal["tracker.yaml"]


async def _artifacts_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the artifact tools unless the turn has a project."""
    return tool_def if ctx.deps.project is not None else None


def _back_channel_error(response: httpx.Response) -> str:
    """Pull the server's detail string off a non-2xx back-channel response."""
    try:
        body = response.json()
    except ValueError:
        return response.text or f"request failed with status {response.status_code}"
    if isinstance(body, dict):
        return str(body.get("detail", body))
    return str(body)


async def read_artifact_impl(deps: TurnDeps, name: str) -> str:
    """Read a session artifact's current content through the back-channel."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/artifacts/{name}",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        msg = f"Could not read {name!r}: {e}"
        raise ModelRetry(msg) from e
    if response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        raise ModelRetry(_back_channel_error(response))
    if not response.is_success:
        return _back_channel_error(response)
    return str(response.json()["content"])


async def write_artifact_impl(
    deps: TurnDeps, name: str, content: str
) -> dict[str, Any]:
    """Write a session artifact's content and run its referee check."""
    try:
        response = await deps.http.put(
            f"{deps.app_base_url}/api/v1/agent/artifacts/{name}",
            headers=_headers(deps),
            json={"content": content},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not write {name!r}: {e}"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(_back_channel_error(response))
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


async def edit_artifact_impl(
    deps: TurnDeps, name: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the unique occurrence of old_string in a session artifact."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/artifacts/{name}/edit",
            headers=_headers(deps),
            json={"old_string": old_string, "new_string": new_string},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not edit {name!r}: {e}"}
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        raise ModelRetry(_back_channel_error(response))
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


@artifact_toolset.tool(prepare=_artifacts_enabled)
async def read_artifact(ctx: RunContext[TurnDeps], name: str) -> str:
    """Read a tracked artifact: tracker.yaml, bundle.yaml or report.md.

    tracker.yaml and report.md scaffold themselves on first read. bundle.yaml
    does not exist until the Runner's first compile_bundle.
    """
    return await read_artifact_impl(ctx.deps, name)


@artifact_toolset.tool(prepare=_artifacts_enabled)
async def write_artifact(
    ctx: RunContext[TurnDeps], name: WritableArtifact, content: str
) -> dict[str, Any]:
    """Write tracker.yaml and run its referee check.

    Returns a verdict of pass/warn/fail/skip findings. Any finding at level
    fail ([FAIL]) must be fixed before moving on. The write persists even
    when the verdict fails, so fix it with a follow-up edit_artifact call.
    bundle.yaml is written by compile_bundle and report.md by
    compile_report, never here.
    """
    return await write_artifact_impl(ctx.deps, name, content)


@artifact_toolset.tool(prepare=_artifacts_enabled)
async def edit_artifact(
    ctx: RunContext[TurnDeps],
    name: WritableArtifact,
    old_string: str,
    new_string: str,
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in tracker.yaml.

    Runs the same referee check as write_artifact. Any finding at level fail
    ([FAIL]) in the returned verdict must be fixed before moving on.
    """
    return await edit_artifact_impl(ctx.deps, name, old_string, new_string)
