"""The periodic tick: reap and prune, sweep stuck runs, evaluate monitors, resume.

Each ``Worker`` (``worker/loop.py``) runs one tick per interval, runs enabled
or not. Each tick runs four phases in
order, each isolated in its own try/except so a failure in one never skips
the next. Phase 0 runs the reaper, settling rows owned by stopped instances.
Phase 1 runs ``sweep_stuck_runs`` and fires its callbacks, skipped when runs
are disabled. Phase 2 runs
``evaluate_monitors`` then ``claim_deliveries``, isolated from each other
too, so an evaluation failure still lets this tick claim and deliver
whatever was already settled and undelivered, this tick's or an earlier
one's. Phase 3 runs ``start_resume_turn`` per delivery phase 2 claimed. A
tick counts as failing, and ``TickHealth``'s counter moves, at most once per
tick no matter how many of the five tries (four phases, the monitor one
split in two) raised.

This module, not ``services/runs/reconcile.py``, imports the agent services
(``evaluate_monitors``, ``claim_deliveries``, ``start_resume_turn``,
``TurnLog``) the monitor-delivery phases need. The tasks layer may
import services, so the eager import here is unremarkable, and it keeps
``reconcile.py``'s ``sweep_stuck_runs`` ignorant of the agent package,
breaking the reconcile-imports-agent cycle this split exists for.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import utcnow
from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.services.agent.monitors import (
    Delivery,
    claim_deliveries,
    evaluate_monitors,
)
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.runs.callback import send_async
from pypsa_app.backend.services.runs.reconcile import sweep_stuck_runs
from pypsa_app.backend.tasks.reaper import reap

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from pypsa_app.backend.services.agent.turn_log import TurnLog

    # How the phase functions hand a fire-and-forget task to the worker, which
    # keeps a reference so it is not garbage collected mid-flight.
    _Track = Callable[[asyncio.Task[Any]], None]

logger = logging.getLogger(__name__)

# Consecutive tick failures before escalating from WARNING to ERROR. One
# minute at the default 10s run_sync_interval.
_ESCALATION_THRESHOLD = 6

# Flips `/health` before the log escalation above.
RECONCILE_UNHEALTHY_AFTER = 3


@dataclass
class TickHealth:
    """The tick's consecutive-failure counter, owned by the ``Worker``.

    Per process by design: it reports this process's own ticks, not the fleet's.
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
    """Phase 0: settle rows of stopped instances, before the delivery claim."""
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


async def _evaluate_phase() -> Exception | None:
    """Phase 2a: evaluate armed monitors.

    Isolated from ``_claim_phase`` below (both still phase 2 of the module
    docstring), so a failure here still lets whatever is already settled and
    undelivered, this tick's own earlier monitors or an earlier tick's, get
    claimed and delivered.
    """
    try:
        await evaluate_monitors()
    except Exception as exc:  # noqa: BLE001 fault isolation, result read by the caller
        return exc
    return None


async def _claim_phase() -> tuple[list[Delivery], Exception | None]:
    """Phase 2b: claim whatever monitors are settled and undelivered."""
    try:
        return await asyncio.to_thread(claim_deliveries), None
    except Exception as exc:  # noqa: BLE001 fault isolation, result read by the caller
        return [], exc


async def _resume_phase(
    deliveries: list[Delivery], log: TurnLog, track: _Track
) -> Exception | None:
    """Phase 3: carry each claimed delivery into its session as a resume turn."""
    try:
        for delivery in deliveries:
            track(asyncio.create_task(start_resume_turn(delivery, log)))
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
    log: TurnLog,
    track: _Track,
    *,
    reconcile: bool = True,
) -> None:
    """One full pass of the phases, folded into ``health`` as one tick."""
    reap_exc = await _reap_phase()
    reconcile_exc = await _reconcile_phase(track) if reconcile else None
    evaluate_exc = await _evaluate_phase()
    deliveries, claim_exc = await _claim_phase()
    resume_exc = await _resume_phase(deliveries, log, track)

    last_exc = next(
        (
            exc
            for exc in (
                resume_exc,
                claim_exc,
                evaluate_exc,
                reconcile_exc,
                reap_exc,
            )
            if exc is not None
        ),
        None,
    )
    _record_tick(health, last_exc)


__all__ = ["ReconcileProbe", "TickHealth", "tick_once"]
