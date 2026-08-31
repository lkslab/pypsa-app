"""Notifying an external system that a run changed status.

Three entry points, one per context the app sends from:

- ``send_after_response`` for a request handler, so the POST goes out once the
  response has been sent;
- ``send_now`` for a background worker, which has no response to wait for;
- ``pending_callback`` plus ``send_async`` for the background sync loop, which
  captures the callback while its DB session is open and sends after closing it.

All three swallow delivery failures and log them. A callback is a courtesy to a
third party: the run's status is already recorded, and an unreachable listener
must not turn a finished run into a failed one.
"""

import logging
from typing import Any, NamedTuple

import httpx
from fastapi import BackgroundTasks

from pypsa_app.backend.models import Run

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0


class PendingCallback(NamedTuple):
    """A callback captured from a Run, safe to send after its session closes."""

    url: str
    payload: dict[str, Any]


def _build_payload(run: Run) -> dict[str, Any]:
    """The body every run callback sends."""
    return {"run_id": str(run.job_id), "status": run.status.value}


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
    except Exception as exc:  # noqa: BLE001
        _log_failure(url, payload, exc)


def pending_callback(run: Run) -> PendingCallback | None:
    """Capture a run's callback for later, or None if it has no url."""
    if not run.callback_url:
        return None
    return PendingCallback(str(run.callback_url), _build_payload(run))


def send_now(run: Run) -> None:
    """Send the run's callback, blocking until it completes."""
    if pending := pending_callback(run):
        _post(pending.url, pending.payload)


def send_after_response(background_tasks: BackgroundTasks, run: Run) -> None:
    """Queue the run's callback to go out once the response has been sent.

    The url and payload are read now, while the run is still attached to the
    request's session, because the task runs after that session is closed.
    """
    if pending := pending_callback(run):
        background_tasks.add_task(_post, pending.url, pending.payload)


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
    except Exception as exc:  # noqa: BLE001
        _log_failure(pending.url, pending.payload, exc)
