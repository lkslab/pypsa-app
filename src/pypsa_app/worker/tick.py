"""The periodic tick: reap and prune, sweep stuck runs, evaluate monitors.

Each ``Worker`` (``worker/loop.py``) runs one tick per interval, runs enabled or not.
Three phases run in order, each isolated in its own try/except so one failure never
skips the next. Phase 0 runs the reaper. Phase 1 runs ``sweep_stuck_runs`` and fires its
callbacks, skipped when runs are disabled. Phase 2 runs ``evaluate_armed``, which
also enqueues the ``delivery`` jobs the worker serves. ``TickHealth``'s counter moves at
most once per tick however many of the three tries raised.

This module, not ``services/runs/reconcile.py``, imports the agent services, which keeps
``sweep_stuck_runs`` off the agent import graph and breaks the reconcile-imports-agent
cycle.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import utcnow
from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.services.agent.announce import announce_monitors
from pypsa_app.backend.services.agent.monitors import evaluate_armed
from pypsa_app.backend.services.runs.callback import send_async
from pypsa_app.backend.services.runs.reconcile import sweep_stuck_runs
from pypsa_app.worker.reaper import reap

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from pypsa_app.backend.services.agent.session_log import SessionLog

    # How the phases hand a fire-and-forget task to the worker, which keeps it alive.
    _Track = Callable[[asyncio.Task[Any]], None]

logger = logging.getLogger(__name__)

# Consecutive tick failures before escalating from WARNING to ERROR. One
# minute at the default 10s run_sync_interval.
_ESCALATION_THRESHOLD = 6

# Flips `/health` before the log escalation above.
RECONCILE_UNHEALTHY_AFTER = 3


@dataclass
class TickHealth:
    """The tick's consecutive-failure counter, owned by the ``Worker`` and per process,
    so it reports only this process's ticks.
    """

    consecutive_failures: int = 0
    total_failures: int = 0
    passes: int = 0
    last_failure_at: datetime | None = None

    @property
    def escalated(self) -> bool:
        return self.consecutive_failures >= _ESCALATION_THRESHOLD


class ReconcileProbe:
    """Tick health of the in-process worker, read when checked."""

    name = "reconcile"

    def __init__(self, get_health: Callable[[], TickHealth | None]) -> None:
        self._get_health = get_health

    async def check(self) -> Check:
        health = self._get_health()
        if health is None:
            return unhealthy("worker not started")
        detail = (
            f"passes={health.passes} failures={health.total_failures} "
            f"consecutive={health.consecutive_failures}"
        )
        if health.consecutive_failures >= RECONCILE_UNHEALTHY_AFTER:
            return unhealthy(detail)
        return healthy(detail)


async def _reap_phase() -> Exception | None:
    """Phase 0: settle rows of stopped instances."""
    try:
        await asyncio.to_thread(reap)
    except Exception as exc:  # noqa: BLE001 fault isolation, result read by the caller
        return exc
    return None


async def _reconcile_phase(track: _Track) -> Exception | None:
    """Phase 1: sweep stuck runs, fire their callbacks."""
    try:
        callbacks = await sweep_stuck_runs()
        for cb in callbacks:
            track(asyncio.create_task(send_async(cb)))
    except Exception as exc:  # noqa: BLE001 fault isolation, result read by the caller
        return exc
    return None


async def _evaluate_phase(log: SessionLog) -> Exception | None:
    """Phase 2: evaluate armed monitors and enqueue their deliveries."""
    try:
        for session_id in await asyncio.to_thread(evaluate_armed):
            await announce_monitors(log, session_id)
    except Exception as exc:  # noqa: BLE001 fault isolation, result read by the caller
        return exc
    return None


def _record_tick(health: TickHealth, last_exc: Exception | None) -> None:
    """Fold one tick's outcome into ``health`` and log it, exactly once.

    WARNING below ``_ESCALATION_THRESHOLD``, ERROR from it on, every failing
    tick. A success after failures logs the recovery at INFO, naming the
    streak, before resetting the counter.
    """
    if last_exc is not None:
        health.consecutive_failures += 1
        health.total_failures += 1
        health.last_failure_at = utcnow()
        level = logging.ERROR if health.escalated else logging.WARNING
        logger.log(
            level,
            "Background tick failed (%d consecutive)",
            health.consecutive_failures,
            exc_info=last_exc,
        )
        return
    if health.consecutive_failures:
        logger.info(
            "Background tick recovered after %d consecutive failure(s)",
            health.consecutive_failures,
        )
    health.consecutive_failures = 0
    health.passes += 1


async def tick_once(
    health: TickHealth,
    track: _Track,
    *,
    log: SessionLog,
    reconcile: bool = True,
) -> None:
    """One full pass of the phases, folded into ``health`` as one tick."""
    reap_exc = await _reap_phase()
    reconcile_exc = await _reconcile_phase(track) if reconcile else None
    evaluate_exc = await _evaluate_phase(log)

    last_exc = next(
        (exc for exc in (evaluate_exc, reconcile_exc, reap_exc) if exc is not None),
        None,
    )
    _record_tick(health, last_exc)


__all__ = ["ReconcileProbe", "TickHealth", "tick_once"]
