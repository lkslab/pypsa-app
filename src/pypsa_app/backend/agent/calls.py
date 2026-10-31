"""How an agent tool reaches the app: a service call over the turn's own `Access`.

Each call opens its own session and re-resolves the turn user's `Access`, so a
user disabled or removed mid-turn is refused on the next call. Refusals and
failures come back as an `{"error": ...}` result instead of raising, since a
tool's default `retries=1` would otherwise fail the whole turn. A tool argument
the parameter schema itself refuses (a `create_chart` definition outside the
union) comes back as pydantic-ai's retry prompt instead, and the charts toolset
raises its retry cap for that reason.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.errors import DomainError, ErrorCode, recordstats_status
from pypsa_app.backend.services.agent.access import (
    load_turn_session,
    turn_scope,
)
from pypsa_app.backend.services.agent.turn_actions import WORKFLOW_CLONE_TASK_NAME
from pypsa_app.backend.services.projects.workflow import workflow_status
from recordstats import RecordStatsError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.agent.access import TurnSession

logger = logging.getLogger(__name__)


class CallError(Exception):
    """A service call that did not return."""

    code: ErrorCode | None = None


class CallRefusal(CallError):  # noqa: N818 named for its pair
    """A `DomainError` below 500 or an invalid argument."""

    def __init__(
        self,
        status: int,
        detail: str,
        code: ErrorCode | None = None,
        body: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.detail = detail
        self.code = code
        self.body = body if body is not None else {"detail": detail}
        super().__init__(detail)


class CallFailure(CallError):  # noqa: N818 named for its pair
    """A `DomainError` of 500 or above, or an unexpected exception."""


def _from_domain(error: DomainError) -> CallRefusal:
    return CallRefusal(error.status_code, error.detail, error.code, error.body())


def _classify(error: Exception, action: str) -> CallError:
    """The `CallError` a service's exception becomes."""
    if isinstance(error, DomainError):
        if error.status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
            return _from_domain(error)
        return CallFailure(f"{action} failed: {error.detail}")
    if isinstance(error, RecordStatsError):
        return CallRefusal(recordstats_status(error), error.detail)
    if isinstance(error, ValidationError):
        return CallRefusal(HTTPStatus.UNPROCESSABLE_ENTITY, str(error))
    logger.error("Agent call failed", extra={"action": action}, exc_info=error)
    return CallFailure(f"{action} failed: {error}")


def _call_sync[T](
    deps: TurnDeps,
    fn: Callable[[Session, Access], T],
    action: str,
    *,
    write: bool,
) -> T:
    with turn_scope(deps.user_id, deps.project_id, action=action, write=write) as (
        db,
        access,
    ):
        return fn(db, access)


async def call[T](
    deps: TurnDeps,
    fn: Callable[[Session, Access], T],
    *,
    action: str,
    write: bool = True,
) -> T:
    """Run the sync service `fn` on its own session in a thread.

    ``action`` names the call in an admin-override audit, ``write`` marks it one.
    Raises `CallRefusal` or `CallFailure`.
    """
    try:
        return await asyncio.to_thread(_call_sync, deps, fn, action, write=write)
    except CallError:
        raise
    except Exception as e:
        raise _classify(e, action) from e


async def acall[T](
    deps: TurnDeps,
    fn: Callable[[Session, Access], Awaitable[T]],
    *,
    action: str,
    write: bool = True,
) -> T:
    """`call` for an async service: the session lives on the event loop."""
    try:
        with turn_scope(deps.user_id, deps.project_id, action=action, write=write) as (
            db,
            access,
        ):
            return await fn(db, access)
    except CallError:
        raise
    except Exception as e:
        raise _classify(e, action) from e


def session_of(db: Session, deps: TurnDeps) -> TurnSession:
    """The turn's agent session row on `db`."""
    return load_turn_session(db, deps.session_id)


def uuid_arg(value: str, name: str) -> uuid.UUID:
    """A model-supplied id as a UUID, else the refusal a bad path or body id earned."""
    try:
        return uuid.UUID(value)
    except ValueError as e:
        raise CallRefusal(
            HTTPStatus.UNPROCESSABLE_ENTITY, f"{name} is not a valid id: {value!r}"
        ) from e


async def result(deps: TurnDeps, awaitable: Awaitable[BaseModel]) -> dict[str, Any]:
    """The JSON object a service call answers, or the policy's `{"error": ...}`."""
    try:
        return (await awaitable).model_dump(mode="json")
    except CallError as e:
        return await error_result(deps, e)


async def error_result(deps: TurnDeps, error: CallError) -> dict[str, Any]:
    """The `{"error": ...}` result the policy gives a failed or refused call."""
    if error.code == ErrorCode.WORKFLOW_NOT_READY:
        return await workflow_not_ready(deps)
    return {"error": str(error)}


async def workflow_not_ready(deps: TurnDeps) -> dict[str, Any]:
    """The shared not-ready result, read live off the project's workflow status.

    `cloning` with an armed clone-task monitor halts the turn until it fires.
    """
    try:
        status = await acall(
            deps,
            lambda db, access: workflow_status(db, access.project),
            action="workflow_status",
            write=False,
        )
    except CallError as e:
        return {"error": f"Could not read the workflow status: {e}"}
    armed = deps.monitors.armed if deps.monitors is not None else []
    task_monitor = next(
        (m for m in armed if m.kind == "task" and m.name == WORKFLOW_CLONE_TASK_NAME),
        None,
    )
    if status.status == "failed":
        message = (
            f"workflow clone failed: {status.error}. Call clone_workflow to retry."
        )
    elif status.status == "ready":
        # The clone can land between the caller's refusal and this read.
        message = "workflow clone just landed, retry the call"
    elif status.status == "cloning" and task_monitor is not None:
        halt_turn(deps, f"monitor {task_monitor.id} armed on task {task_monitor.name}")
        message = (
            f"workflow not ready: monitor {task_monitor.id} on the clone task is "
            "armed, the session resumes when it lands"
        )
    elif status.status == "cloning":
        message = "workflow clone in progress, wait for it"
    else:
        message = "workflow not ready, call clone_workflow first"
    return {"error": message}
