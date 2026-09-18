"""Tools over the artifact back-channel: the consultant's tracker.yaml.

Thin wrappers over the three artifact routes. A write or edit call returns
the referee's verdict for the file the model just changed, a list of
pass/warn/fail/skip findings. Any finding at level fail ([FAIL]) must be
fixed before the artifact is considered done. Warn findings are advisory.

The consultant reads all three artifacts but writes only tracker.yaml:
bundle.yaml belongs to the Runner (`agent.runner`) and report.md to the
report writer (`agent.report_writer`), each reusing the `*_impl` functions
here on its one file. Visible whenever the turn has a project with the
study skill active, independent of exec being enabled, so artifacts work in
server mode with code execution off.
"""

import logging
from http import HTTPStatus
from typing import Any, Literal

import httpx
import yaml
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, json_dict
from agent.deps import headers as _headers
from agent.skills import study_active

log = logging.getLogger(__name__)

artifact_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

# The heading a nested agent's dispatch prompt puts over the rendered tracker.
TRACKER_HEADING = "Study framing (tracker.yaml):"

# The one artifact the consultant writes; bundle.yaml is the Runner's and
# report.md the report writer's.
WritableArtifact = Literal["tracker.yaml"]


async def _artifacts_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the artifact tools unless the turn has a project with the study
    skill active."""
    deps = ctx.deps
    return tool_def if deps.project is not None and study_active(deps) else None


class _Refusal(ModelRetry):
    """A back-channel read refused with a 4xx: the message is the answer."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


def _is_refusal(e: ModelRetry) -> bool:
    return isinstance(e, _Refusal) and e.status < HTTPStatus.INTERNAL_SERVER_ERROR


def _back_channel_error(response: httpx.Response) -> str:
    """Pull the server's detail string off a non-2xx back-channel response."""
    try:
        body = response.json()
    except ValueError:
        return response.text or f"request failed with status {response.status_code}"
    if isinstance(body, dict):
        return str(body.get("detail", body))
    return str(body)


async def fetch_artifact(deps: TurnDeps, name: str) -> str:
    """A session artifact's current content; any failure is a ModelRetry."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/artifacts/{name}",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        msg = f"Could not read {name!r}: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise _Refusal(_back_channel_error(response), status=response.status_code)
    return str(response.json()["content"])


async def read_artifact_impl(deps: TurnDeps, name: str) -> str:
    """Read a session artifact through the back-channel, for a tool.

    A refusal (4xx) is returned as its message so the model reads it as the
    tool's answer; a transport or server failure stays a ModelRetry.
    """
    try:
        return await fetch_artifact(deps, name)
    except ModelRetry as e:
        if _is_refusal(e):
            return str(e)
        raise


def render_tracker(text: str) -> str:
    """The settled tracker keys as `key: value (why)` lines for a prompt."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return "tracker.yaml could not be parsed"
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, dict) or not keys:
        return "no keys settled yet"
    lines = []
    for key, entry in keys.items():
        if isinstance(entry, dict):
            value, why = entry.get("value"), entry.get("why", "")
        else:
            value, why = entry, ""
        line = f"{key}: {value}"
        if why:
            line += f" ({why})"
        lines.append(line)
    return "\n".join(lines)


def settled_keys(text: str) -> dict[str, Any]:
    """Every settled key's value by id, empty when unparsable: the lenient
    lookup a nested agent's dispatch reads ids out of (the backend's
    `settled_entries`, mirrored)."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, dict):
        return {}
    return {
        str(kid): entry.get("value")
        for kid, entry in keys.items()
        if isinstance(entry, dict)
    }


async def tracker_text(deps: TurnDeps, *, reader: str) -> str | None:
    """The tracker's raw text for a dispatch, or None without one.

    None when the session has no project or the tracker cannot be read;
    the dispatch says so in the prompt instead of failing, since the study
    framing is context, not an input the agent cannot work without.
    """
    if deps.project is None:
        return None
    try:
        return await fetch_artifact(deps, "tracker.yaml")
    except ModelRetry as e:
        log.warning(
            "%s could not read tracker.yaml: %s",
            reader,
            e,
            extra={"project_id": deps.project.project_id},
        )
        return None


async def read_tracker(deps: TurnDeps, *, reader: str) -> str | None:
    """The tracker rendered for a nested agent's prompt, or None without one.

    None when the session has no project or the tracker cannot be read;
    the dispatch says so in the prompt instead of failing, since the study
    framing is context, not an input the agent cannot work without.
    """
    text = await tracker_text(deps, reader=reader)
    return None if text is None else render_tracker(text)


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
