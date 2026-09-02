"""Prefect-state reconciliation: the crash net for non-terminal runs.

Every run executes as a Prefect flow run whose id is ``Run.id`` (local
in-process, HPC through the Snakedispatch wrapper flow), and both flows write
their own terminal snapshot and fire their own callback on a fresh terminal
transition (``tasks/run_flows.py``). So on a healthy day this poller finds
nothing to do: its job is the failure a flow cannot report about itself — the
worker got SIGKILLed, the flow died between the row's insert and its own
first write, or Prefect lost the flow run outright. It never mirrors logs or
task-level state, only the row's coarse status, and only forward: a row is
never moved back to an earlier non-terminal stage, and a terminal row is
never revisited (it is excluded from the query that feeds this in the first
place).

Runs in both app modes, on the one loop the lifespan starts either way
(``main.py``) — in local mode it is the *only* status writer besides the flow
itself; in server mode the flow already reports itself, so this is purely the
crash net. The loop also carries the agent-resume sweep verbatim from the
sync loop it replaces, since a settled agent-linked run needs the same
"notice it and act once" treatment.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from prefect import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
from sqlalchemy import select

if TYPE_CHECKING:
    from prefect.client.schemas.objects import FlowRun

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, _utcnow
from pypsa_app.backend.services.callback import (
    PendingCallback,
    pending_callback,
    send_async,
)
from pypsa_app.backend.services.run_status import (
    TERMINAL_STATUSES,
    coarse_from_prefect_state,
)

logger = logging.getLogger(__name__)

# Hold references to fire-and-forget callback/resume tasks so they are not
# garbage collected mid-flight.
_background_tasks: set[asyncio.Task[Any]] = set()

# A row this young whose flow run cannot be found at all is not necessarily
# crashed yet — read consistency lag, not a lost flow. Older than this, a
# still-missing flow run is presumed gone for good.
_SUBMIT_VISIBILITY_LAG = timedelta(seconds=60)

# Rank of the two non-terminal coarse statuses. A terminal status always
# outranks both, unconditionally; between the two, this is what makes a
# transition "forward" versus a regression.
_RANK = {RunStatus.QUEUED: 0, RunStatus.RUNNING: 1}


def _advances(old: RunStatus, new: RunStatus) -> bool:
    """True when moving ``old`` to ``new`` is forward, never a regression."""
    if new in TERMINAL_STATUSES:
        return True
    return _RANK[new] > _RANK[old]


def _coarse_status(run: Run, flow_run: FlowRun | None) -> RunStatus | None:
    """What ``run``'s row should read given its flow run's live state.

    None means "nothing to act on": the flow run is missing but the row is
    still within the submit-visibility lag, or (in principle) it reports no
    state at all yet.
    """
    if flow_run is None:
        age = _utcnow() - (run.created_at or _utcnow())
        if age < _SUBMIT_VISIBILITY_LAG:
            return None
        return RunStatus.CRASHED
    if flow_run.state_type is None:
        return None
    return coarse_from_prefect_state(flow_run.state_type)


def _reconcile_row(run: Run, flow_run: FlowRun | None) -> bool:
    """Apply one row's forward-only transition. True when it needs a callback."""
    new_status = _coarse_status(run, flow_run)
    if new_status is None or not _advances(run.status, new_status):
        return False
    run.status = new_status
    fresh_terminal = new_status in TERMINAL_STATUSES
    if fresh_terminal and run.completed_at is None:
        run.completed_at = _utcnow()
    return fresh_terminal


async def reconcile_runs() -> list[PendingCallback]:
    """One reconciliation pass over every non-terminal run.

    Returns the callbacks the caller sends once this function's DB session is
    closed, so a slow or unreachable listener never pins a pooled connection.
    """
    db = new_session()
    try:
        non_terminal = db.scalars(
            select(Run).where(Run.status.notin_(TERMINAL_STATUSES))
        ).all()
        if not non_terminal:
            return []

        async with get_client() as client:
            flow_runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(
                    id=FlowRunFilterId(any_=[run.id for run in non_terminal])
                )
            )
        by_id = {flow_run.id: flow_run for flow_run in flow_runs}

        due_callback = [
            run for run in non_terminal if _reconcile_row(run, by_id.get(run.id))
        ]
        db.commit()
        return [cb for run in due_callback if (cb := pending_callback(run))]
    finally:
        db.close()


def _track(task: asyncio.Task[Any]) -> None:
    """Hold a fire-and-forget task so it is not garbage collected."""
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def run_reconcile_loop(interval: float = 10.0) -> None:
    """Periodically reconcile non-terminal runs and resume settled agent runs."""
    while True:
        await asyncio.sleep(interval)
        try:
            # Lazy import breaks the reconcile<->agent_resume cycle. Inside the
            # try so an import failure cannot kill all reconciliation. Cached
            # after success.
            from pypsa_app.backend.services.agent_resume import (  # noqa: PLC0415
                find_pending_resumes,
                start_resume_turn,
            )

            callbacks = await reconcile_runs()
            for cb in callbacks:
                _track(asyncio.create_task(send_async(cb)))
            resume_ids = await asyncio.to_thread(find_pending_resumes)
            for run_id in resume_ids:
                _track(asyncio.create_task(start_resume_turn(run_id)))
        except Exception:  # noqa: BLE001 loop must survive any one iteration's failure
            logger.warning("Background run reconcile failed", exc_info=True)


__all__ = ["reconcile_runs", "run_reconcile_loop"]
