"""Bearer-secret auth for every exec-host route but `/health`."""

import secrets
from collections.abc import Callable
from typing import Annotated

from fastapi import Header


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
