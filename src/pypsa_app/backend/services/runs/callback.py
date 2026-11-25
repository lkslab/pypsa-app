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
from typing import Any, NamedTuple, Protocol
from urllib.parse import urlparse

import httpx

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0


class PendingCallback(NamedTuple):
    """A callback built from a status write, safe to send after the session closes."""

    url: str
    payload: dict[str, Any]


def is_allowed_callback_host(host: str, allowed: list[str]) -> bool:
    """Whether ``host`` is one of ``allowed`` or a subdomain of one."""
    return any(host == d or host.endswith(f".{d}") for d in allowed)


def check_callback_domain(url: str | None) -> None:
    """Raise ``UnprocessableError`` unless ``url`` is absent or on an allowed host."""
    if url is None:
        return
    allowed = settings.resolved_callback_domains
    if not allowed:
        msg = "Callbacks are not enabled on this server"
        raise UnprocessableError(msg)
    host = urlparse(url).hostname or ""
    if not is_allowed_callback_host(host, allowed):
        msg = f"callback_url host '{host}' is not in the allowed domains"
        raise UnprocessableError(msg)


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
        redacted_callback_url(url),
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


class CallbackSender(Protocol):
    """Delivers a captured callback, best effort."""

    def send_pending(self, pending: PendingCallback | None) -> None:
        """Send blocking, a no-op for None."""
        ...

    async def send_async(self, pending: PendingCallback) -> None:
        """Send from async code."""
        ...


class HttpCallbackSender:
    """POSTs the callback to its url. Never raises."""

    def send_pending(self, pending: PendingCallback | None) -> None:
        if pending is not None:
            _post(pending.url, pending.payload)

    async def send_async(self, pending: PendingCallback) -> None:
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


sender: Holder[CallbackSender] = Holder(HttpCallbackSender)


def send_pending(pending: PendingCallback | None) -> None:
    """Send an already-captured callback, blocking until it completes, a no-op for None.

    For sync callers that captured it while their session was open and send it after
    closing it.
    """
    sender.current().send_pending(pending)


async def send_async(pending: PendingCallback) -> None:
    """Send a captured callback from async code. Never raises."""
    await sender.current().send_async(pending)
