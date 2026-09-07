"""Correlation ids threaded through a request, a Prefect flow, or a task.

Three independent contextvars rather than one bag: a background flow binds
``run_id`` with no request in flight, and ``_execute`` layers ``task_id`` on
top of whichever of the other two is already set.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
run_id_var: ContextVar[str | None] = ContextVar("run_id", default=None)
task_id_var: ContextVar[str | None] = ContextVar("task_id", default=None)

# 1-128 printable, non-whitespace ASCII: permissive enough for a caller's own
# trace id format, tight enough to keep the header out of log injection.
_MAX_LEN = 128


def _is_valid(value: str) -> bool:
    return (
        bool(value)
        and len(value) <= _MAX_LEN
        and value.isascii()
        and value.isprintable()
    )


def current_context() -> dict[str, str]:
    """The correlation ids currently bound, keyed by name. Unset ones omitted."""
    values = {
        "request_id": request_id_var.get(),
        "run_id": run_id_var.get(),
        "task_id": task_id_var.get(),
    }
    return {key: value for key, value in values.items() if value is not None}


@contextmanager
def bound(
    *,
    run_id: uuid.UUID | str | None = None,
    task_id: uuid.UUID | str | None = None,
) -> Iterator[None]:
    """Bind the given correlation ids for the duration of the block."""
    run_token = run_id_var.set(str(run_id)) if run_id is not None else None
    task_token = task_id_var.set(str(task_id)) if task_id is not None else None
    try:
        yield
    finally:
        if run_token is not None:
            run_id_var.reset(run_token)
        if task_token is not None:
            task_id_var.reset(task_token)


class RequestIdMiddleware:
    """Pure ASGI: binds ``request_id_var`` and echoes ``X-Request-ID``.

    Non-HTTP scopes (lifespan, websocket) pass through untouched — there is
    no response to stamp a header onto, and lifespan has no request to
    correlate.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-request-id")
        candidate = (
            incoming.decode("ascii", errors="replace") if incoming is not None else None
        )
        request_id = (
            candidate if candidate and _is_valid(candidate) else uuid.uuid4().hex
        )

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(raw=message["headers"]).append(
                    REQUEST_ID_HEADER, request_id
                )
            await send(message)

        token = request_id_var.set(request_id)
        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:  # noqa: TRY203 -- intentional no-op, see comment below
            # An exception this deep escapes every user middleware, this one
            # included, straight to Starlette's ServerErrorMiddleware, which
            # sits outside all of them and builds its 500 response only
            # after this frame has already unwound. Leave the var bound so
            # the catch-all handler can still read it; the request ends
            # right after, so nothing else ever observes the leftover value.
            raise
        else:
            request_id_var.reset(token)
