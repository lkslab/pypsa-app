"""The periodic tick: reap, reconcile runs, evaluate monitors, resume settled turns.

One loop, one process-wide instance, always started by the lifespan in both
app modes (``main.py``), runs enabled or not. Each tick runs four phases in
order, each isolated in its own try/except so a failure in one never skips
the next. Phase 0 runs the reaper, settling rows owned by stopped instances.
Phase 1 runs ``reconcile_runs`` then ``sweep_stuck_runs`` and fires their
callbacks, skipped when runs are disabled. Phase 2 runs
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
``reconcile.py``'s own ``reconcile_runs`` ignorant of the agent package,
breaking the reconcile-imports-agent cycle this split exists for.
"""

from __future__ import annotations

import asyncio
import logging
import random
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
from pypsa_app.backend.services.runs.reconcile import reconcile_runs, sweep_stuck_runs
from pypsa_app.backend.tasks.reaper import reap

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from pypsa_app.backend.services.agent.turn_log import TurnLog

    # What `run_tick_loop`'s local `_track` closure looks like to the phase
    # functions it is threaded into, so they can track a fire-and-forget
    # task without reaching into the loop's own state.
    _Track = Callable[[asyncio.Task[Any]], None]

logger = logging.getLogger(__name__)

# Consecutive tick failures before escalating from WARNING to ERROR. One
# minute at the default 10s run_sync_interval.
_ESCALATION_THRESHOLD = 6

# Consecutive failed passes before `/health` reports the reconcile loop unhealthy,
# earlier than the log escalation above so the probe flips before the loud log.
RECONCILE_UNHEALTHY_AFTER = 3


def _jittered(interval: float) -> float:
    """``interval`` scaled by 0.8 to 1.2, so replicas do not tick in lockstep."""
    return interval * random.uniform(0.8, 1.2)  # noqa: S311 - jitter, not security


@dataclass
class TickHealth:
    """The tick loop's consecutive-failure counter, owned by the lifespan.

    Per process by design: it reports this process's own loop, not the fleet's,
    which is what the reconcile probe publishes through `/health`.
    One instance per process, constructed by ``boot.make_lifespan`` and stashed
    on ``app.state.tick_health`` as well as passed into the loop.
    """

    consecutive_failures: int = 0
    total_failures: int = 0
    passes: int = 0
    last_failure_at: datetime | None = None

    @property
    def escalated(self) -> bool:
        return self.consecutive_failures >= _ESCALATION_THRESHOLD


class ReconcileProbe:
    name = "reconcile"

    def __init__(self, health: TickHealth) -> None:
        self._health = health

    async def check(self) -> Check:
        health = self._health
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
    """Phase 1: reconcile non-terminal runs, then sweep, fire their callbacks."""
    try:
        callbacks = await reconcile_runs()
        callbacks += await sweep_stuck_runs()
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


async def run_tick_loop(
    interval: float,
    health: TickHealth,
    *,
    log: TurnLog,
    reconcile: bool = True,
) -> None:
    """Periodically reconcile non-terminal runs and deliver settled monitors.

    ``reconcile=False`` (runs disabled) skips phase 1 and keeps monitor
    delivery, which a workflow clone monitor needs without any backend.

    Each of the four phases (``_reap_phase``, ``_reconcile_phase``, the pair
    making up phase 2, ``_resume_phase``) isolates its own exception and hands it back
    instead of raising, so one phase failing never stops the next from
    running this same tick. Whichever phase(s) failed, the tick counts as one
    failure against ``health``, and the last exception seen is what
    ``_record_tick``'s log line carries.

    Owns a local set of fire-and-forget callback/resume tasks so they are not
    garbage collected mid-flight. On cancellation (shutdown), the ``finally``
    awaits whatever is still outstanding with ``return_exceptions=True``, so a
    resume scheduled just before the loop was cancelled still finishes.
    """
    tasks: set[asyncio.Task[Any]] = set()

    def _track(task: asyncio.Task[Any]) -> None:
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    try:
        while True:
            await asyncio.sleep(_jittered(interval))
            await tick_once(health, log, _track, reconcile=reconcile)
    finally:
        await asyncio.gather(*tasks, return_exceptions=True)


__all__ = ["ReconcileProbe", "TickHealth", "run_tick_loop", "tick_once"]
