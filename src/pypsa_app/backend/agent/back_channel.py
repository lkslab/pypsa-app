"""The one way an agent tool calls the app's back channel, and its error policy.

Every non-2xx comes back as an `{"error": ...}` result rather than raised,
since a tool's default `retries=1` would otherwise fail the whole turn. A 422
is a refusal like any other and returns its detail, so the model reads it and
decides for itself whether to change its arguments. A transport error or a
5xx is a failure, reported the same way. A `workflow_not_ready` refusal
becomes `workflow_not_ready`'s own result. A refusal raises
`BackChannelRefusal` instead for a caller that branches on it. A caller with
a success-only side effect calls `send` and hands a `BackChannelError` to
`error_result`.
"""

from http import HTTPStatus
from typing import Any

import httpx

from agent_contract.errors import ErrorCode
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn, headers, json_dict

# The fixed name arm_monitor gives the workflow clone's own task monitor
# (backchannel/workflow.py), so a not-ready site can pick it out of
# deps.monitors.armed instead of treating any armed task monitor as it.
WORKFLOW_CLONE_TASK_NAME = "workflow clone"

_CODES = {code.value for code in ErrorCode}


class BackChannelError(Exception):
    """A back-channel call that did not answer 2xx."""

    status: int | None = None
    code: ErrorCode | None = None


class BackChannelRefusal(BackChannelError):  # noqa: N818 named for its pair
    """A non-5xx answer the app meant, a 422 included."""

    def __init__(self, response: httpx.Response) -> None:
        self.status = response.status_code
        self.body = _body(response)
        self.detail = _detail(response, self.body)
        code = self.body.get("code")
        self.code = ErrorCode(code) if code in _CODES else None
        super().__init__(self.detail)


class BackChannelFailure(BackChannelError):  # noqa: N818 named for its pair
    """A transport error or a 5xx, so the app gave no meant answer."""


def _body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _detail(response: httpx.Response, body: dict[str, Any]) -> str:
    if "detail" in body:
        return str(body["detail"])
    return response.text or f"request failed with status {response.status_code}"


def project_path(deps: TurnDeps, suffix: str) -> str:
    """`/projects/{id}{suffix}`, the public route of the turn's project."""
    if deps.project is None:
        msg = "no project on this turn"
        raise BackChannelFailure(msg)
    return f"/projects/{deps.project.project_id}{suffix}"


async def send(deps: TurnDeps, method: str, path: str, **kw: Any) -> httpx.Response:
    """Send one request to `/api/v1{path}`, returning a 2xx response.

    Raises `BackChannelFailure` on a transport error or a 5xx, and
    `BackChannelRefusal` on any other non-2xx.
    """
    url = f"{deps.app_base_url}/api/v1{path}"
    try:
        response = await deps.http.request(method, url, headers=headers(deps), **kw)
    except httpx.HTTPError as e:
        msg = f"{method} {path} failed: {e}"
        raise BackChannelFailure(msg) from e
    if response.is_success:
        return response
    if response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        msg = f"{method} {path} failed: {_detail(response, _body(response))}"
        raise BackChannelFailure(msg)
    raise BackChannelRefusal(response)


async def back_channel(
    deps: TurnDeps, method: str, path: str, *, refusals: bool = False, **kw: Any
) -> dict[str, Any]:
    """The JSON object a back-channel call answers, or the policy's result.

    `refusals=True` re-raises a refusal other than `workflow_not_ready`, for
    a caller that branches on its status or code.
    """
    try:
        return json_dict(await send(deps, method, path, **kw))
    except BackChannelError as e:
        not_ready = e.code == ErrorCode.WORKFLOW_NOT_READY
        if refusals and isinstance(e, BackChannelRefusal) and not not_ready:
            raise
        return await error_result(deps, e)


async def error_result(deps: TurnDeps, error: BackChannelError) -> dict[str, Any]:
    """The `{"error": ...}` result the policy gives a failed or refused call."""
    if error.code == ErrorCode.WORKFLOW_NOT_READY:
        return await workflow_not_ready(deps)
    return {"error": str(error)}


async def workflow_not_ready(deps: TurnDeps) -> dict[str, Any]:
    """The shared not-ready result, read live off GET /projects/{id}/workflow.

    `failed` names the last clone attempt's error and points back at
    clone_workflow. `cloning` with an armed clone-task monitor in
    `deps.monitors` halts the turn, the session resumes once that monitor
    fires. With no such monitor it just says a clone is already running.
    `absent` just points at clone_workflow, nothing to wait on yet.
    """
    try:
        response = await send(deps, "GET", project_path(deps, "/workflow"))
    except BackChannelError as e:
        return {"error": f"Could not read the workflow status: {e}"}
    body = json_dict(response)
    status = body["status"]
    armed = deps.monitors.armed if deps.monitors is not None else []
    task_monitor = next(
        (m for m in armed if m.kind == "task" and m.name == WORKFLOW_CLONE_TASK_NAME),
        None,
    )
    if status == "failed":
        message = (
            f"workflow clone failed: {body['error']}. Call clone_workflow to retry."
        )
    elif status == "ready":
        # The clone can land between a caller's own not-ready refusal and
        # this follow-up read, so `ready` is reachable here too: tell the
        # model to retry its call instead of re-cloning.
        message = "workflow clone just landed, retry the call"
    elif status == "cloning" and task_monitor is not None:
        halt_turn(deps, f"monitor {task_monitor.id} armed on task {task_monitor.name}")
        message = (
            f"workflow not ready: monitor {task_monitor.id} on the clone task is "
            "armed, the session resumes when it lands"
        )
    elif status == "cloning":
        message = "workflow clone in progress, wait for it"
    else:
        message = "workflow not ready, call clone_workflow first"
    return {"error": message}
