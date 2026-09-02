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
    import uuid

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

# read_flow_runs is capped by the server's own default page limit; querying
# more ids than that in one call would silently drop the tail, which then
# reads as "missing" and gets falsely marked CRASHED. Chunk to stay under it,
# and pass the same number as an explicit limit so a chunk this size is never
# itself truncated by whatever the server's default happens to be.
_FLOW_RUN_QUERY_BATCH = 200

# Rank of the two non-terminal coarse statuses. A terminal status always
# outranks both, unconditionally; between the two, this is what makes a
# transition "forward" versus a regression.
_RANK = {RunStatus.QUEUED: 0, RunStatus.RUNNING: 1}

# How long a RUNNING row can go without a heartbeat before its worker is
# presumed dead. Prefect itself has no idea: a SIGKILLed worker leaves its
# flow run RUNNING forever (Prefect 3 runners heartbeat nothing back by
# default), so this app-level signal is the only thing that ever catches it.
# Comfortably above both wrapper flows' bump intervals (~5s HPC poll tick,
# ~15s local helper thread) so a couple of missed ticks are not a false alarm.
_HEARTBEAT_STALE = timedelta(seconds=120)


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


def _heartbeat_stale(run: Run) -> bool:
    """True when a RUNNING row's worker has gone silent past the stale threshold.

    Falls back through ``started_at`` to ``created_at`` for a row whose flow
    only just reached RUNNING and has not had a chance to bump the heartbeat
    yet, same as ``_coarse_status``'s own fallback for a missing flow run.
    """
    last_seen = run.heartbeat_at or run.started_at or run.created_at or _utcnow()
    return _utcnow() - last_seen > _HEARTBEAT_STALE


def _reconcile_row(run: Run, flow_run: FlowRun | None) -> bool:
    """Apply one row's forward-only transition. True when it needs a callback.

    A row Prefect still reports RUNNING is re-read as CRASHED when its
    heartbeat has gone stale, *before* the forward-only check: a row already
    RUNNING targeting RUNNING again is not itself a forward move and would
    otherwise never reach this rewrite. QUEUED targets skip the check
    entirely — a flow run legitimately waiting for a worker has no heartbeat
    to give yet, and that is not a dead worker.
    """
    new_status = _coarse_status(run, flow_run)
    if new_status is None:
        return False
    if new_status is RunStatus.RUNNING and _heartbeat_stale(run):
        new_status = RunStatus.CRASHED
    if not _advances(run.status, new_status):
        return False
    run.status = new_status
    fresh_terminal = new_status in TERMINAL_STATUSES
    if fresh_terminal and run.completed_at is None:
        run.completed_at = _utcnow()
    return fresh_terminal


def _select_non_terminal_ids() -> list[uuid.UUID]:
    """Blocking DB read, run off the event loop by the caller."""
    with new_session() as db:
        ids = db.scalars(select(Run.id).where(Run.status.notin_(TERMINAL_STATUSES)))
        return list(ids)


async def _read_flow_runs(ids: list[uuid.UUID]) -> dict[uuid.UUID, FlowRun]:
    """Every id's flow run, batched under the server's page cap.

    No DB session is open while this awaits: the caller reads ids first, this
    only talks to the Prefect API, and the caller writes the result back in a
    separate step.
    """
    by_id: dict[uuid.UUID, FlowRun] = {}
    async with get_client() as client:
        for start in range(0, len(ids), _FLOW_RUN_QUERY_BATCH):
            batch = ids[start : start + _FLOW_RUN_QUERY_BATCH]
            flow_runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=batch)),
                limit=len(batch),
            )
            by_id.update({flow_run.id: flow_run for flow_run in flow_runs})
    return by_id


def _apply_updates(
    ids: list[uuid.UUID], by_id: dict[uuid.UUID, FlowRun]
) -> list[PendingCallback]:
    """Write the reconciled rows, run off the event loop by the caller.

    Re-selects the rows fresh rather than trusting the caller's earlier read:
    a row a flow itself settled between that select and this write must be
    excluded here (the ``notin_`` below), or this would clobber it and fire a
    second, duplicate callback on top of the flow's own.
    """
    db = new_session()
    try:
        rows = db.scalars(
            select(Run).where(Run.id.in_(ids), Run.status.notin_(TERMINAL_STATUSES))
        ).all()
        due_callback = [row for row in rows if _reconcile_row(row, by_id.get(row.id))]
        db.commit()
        return [cb for run in due_callback if (cb := pending_callback(run))]
    finally:
        db.close()


async def reconcile_runs() -> list[PendingCallback]:
    """One reconciliation pass over every non-terminal run.

    Three steps, none of them holding a DB session across the Prefect API
    call: select the ids (thread), read their flow runs (this coroutine, no
    session open), write the result back (thread, re-checking each row fresh).
    Returns the callbacks the caller sends once this has returned, so a slow
    or unreachable listener never pins a pooled connection.
    """
    ids = await asyncio.to_thread(_select_non_terminal_ids)
    if not ids:
        return []
    by_id = await _read_flow_runs(ids)
    return await asyncio.to_thread(_apply_updates, ids, by_id)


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
