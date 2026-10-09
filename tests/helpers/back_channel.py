"""Back-channel refusal bodies shaped like the app's own error handler."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from agent_contract.errors import ErrorCode


def refusal(
    status: int,
    detail: str = "refused",
    code: ErrorCode | None = None,
    **extra: Any,
) -> httpx.Response:
    """A non-2xx response carrying `detail`, `code` when set, and `extra`."""
    body: dict[str, Any] = {"detail": detail, **extra}
    if code is not None:
        body["code"] = str(code)
    return httpx.Response(status, json=body)
