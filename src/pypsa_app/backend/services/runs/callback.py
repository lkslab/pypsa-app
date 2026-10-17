"""Notifying an external system that a run changed status.

One entry point: ``pending_callback`` plus ``send_async`` (async) or
``send_pending`` (blocking), for a caller that wants to send after its DB
session has closed, so a slow or unreachable listener never pins a pooled
connection.

Both send functions swallow delivery failures and log them. A callback is a
courtesy to a third party: the run's status is already recorded, and an
unreachable listener must not turn a finished run into a failed one.
"""

import logging
import uuid
from typing import Any, NamedTuple
from urllib.parse import urlparse

import httpx

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0


class PendingCallback(NamedTuple):
    """A callback built from a status write, safe to send after the session closes."""

    url: str
    payload: dict[str, Any]


class CallbackDomainError(DomainError):
    """Refused: a callback url on a server that does not allow its host."""

    status_code = 422


def check_callback_domain(url: str | None) -> None:
    """Raise ``CallbackDomainError`` unless ``url`` is absent or on an allowed host."""
    if url is None:
        return
    allowed = settings.resolved_callback_domains
    if not allowed:
        msg = "Callbacks are not enabled on this server"
        raise CallbackDomainError(msg)
    host = urlparse(url).hostname or ""
    if not any(host == d or host.endswith(f".{d}") for d in allowed):
        msg = f"callback_url host '{host}' is not in the allowed domains"
        raise CallbackDomainError(msg)


def redacted_callback_url(url: str | None) -> str | None:
    """``url`` with its path, query and credentials replaced by ``***``."""
    if not url:
        return None
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.hostname}/***"


def _log_failure(url: str, payload: dict[str, Any], exc: Exception) -> None:
    logger.warning(
        "Callback failed for run %s to %s",
        payload.get("run_id"),
        url,
        exc_info=exc,
    )


def _post(url: str, payload: dict[str, Any]) -> None:
    """Blocking POST. Never raises."""
    try:
        httpx.post(url, json=payload, timeout=_TIMEOUT, follow_redirects=False)
    except Exception as exc:  # noqa: BLE001 best-effort delivery, never raises
        _log_failure(url, payload, exc)


def pending_callback(
    run_id: uuid.UUID, status: RunStatus, callback_url: str | None
) -> PendingCallback | None:
    """Capture a callback for the status just written, or None without a url."""
    if not callback_url:
        return None
    return PendingCallback(
        str(callback_url), {"run_id": str(run_id), "status": status.value}
    )


def send_pending(pending: PendingCallback | None) -> None:
    """Send an already-captured callback, blocking until it completes.

    The blocking counterpart to ``send_async``, for sync callers (Prefect flow
    code) that captured the callback while their DB session was still open and
    want to send it only after that session has closed. A no-op for None, so a
    caller can pass the result of a conditional capture straight through.
    """
    if pending is not None:
        _post(pending.url, pending.payload)


async def send_async(pending: PendingCallback) -> None:
    """Send a captured callback from async code. Never raises."""
    try:
        async with httpx.AsyncClient() as client:
            await client.post(
                pending.url,
                json=pending.payload,
                timeout=_TIMEOUT,
                follow_redirects=False,
            )
    except Exception as exc:  # noqa: BLE001 best-effort delivery, never raises
        _log_failure(pending.url, pending.payload, exc)
