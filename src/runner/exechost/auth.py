"""Bearer-secret auth and the runtime guard for every exec-host route but `/health`."""

import secrets
from collections.abc import Callable
from typing import Annotated

from fastapi import Header, Request

from runner.errors import RuntimeUnavailableError
from runner.exechost.wire import RUNTIME_HEADER


class UnauthorizedError(Exception):
    """The request carried no bearer secret, or the wrong one."""


def bearer_dependency(secret: str) -> Callable[[str | None], None]:
    expected = secret.encode()

    def require_bearer(
        authorization: Annotated[str | None, Header()] = None,
    ) -> None:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            token.encode(), expected
        ):
            msg = "missing or invalid bearer secret"
            raise UnauthorizedError(msg)

    return require_bearer


def runtime_dependency(runtime: str) -> Callable[[Request], None]:
    """Refuse a request whose `X-Exec-Runtime` names a runtime other than `runtime`.

    A request without the header passes; the client sends it whenever it was
    told which runtime to expect.
    """

    def require_runtime(request: Request) -> None:
        expected = request.headers.get(RUNTIME_HEADER)
        if expected is not None and expected != runtime:
            msg = f"exec host reports runtime {runtime}, expected {expected}"
            raise RuntimeUnavailableError(msg)

    return require_runtime
