"""Prefect-state reconciliation: the crash net for non-terminal runs.

Every run executes as one Prefect flow run whose id is ``Run.id`` (local
in-process, HPC through the same flow's compute-backend seam), and that flow
writes its own terminal snapshot and fires its own callback on a fresh
terminal transition (``tasks/run_flow.py``). So on a healthy day this poller
finds nothing to do: its job is the failure a flow cannot
report about itself — the worker got SIGKILLed, the flow died between the
row's insert and its own first write, Prefect lost the flow run outright, or
a run got stuck queued past ``settings.run_max_queue_age`` with no worker in
sight, or stuck running past ``settings.run_max_duration``. It never mirrors logs
or task-level state, only the row's coarse status, and only forward: a row
is never moved back to an earlier non-terminal stage, and a terminal row is
never revisited (it is excluded from the query that feeds this in the first
place).

Runs in both app modes, called every tick by the loop the lifespan starts
either way (``tasks/tick.py``). In local mode it is the *only* status writer
besides the flow itself. In server mode the flow already reports itself, so
this is purely the crash net. Reconciliation itself never touches the agent
package, its own monitor-evaluation and resume-delivery phases live in
``tasks/tick.py`` instead, keeping this module off the agent-import graph.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, timedelta
from typing import TYPE_CHECKING, NamedTuple

from prefect import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
from sqlalchemy import select

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from prefect.client.schemas.objects import FlowRun

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ComputeBackendRow, Run, RunStatus, utcnow
from pypsa_app.backend.services.projects.workdir import project_dir
from pypsa_app.backend.services.runs import backend_registry
from pypsa_app.backend.services.runs.callback import PendingCallback, pending_callback
from pypsa_app.backend.services.runs.compute import JobNotFoundError
from pypsa_app.backend.services.runs.control import cancel_prefect_run
from pypsa_app.backend.services.runs.dispatch import dispatch_adoption
from pypsa_app.backend.services.runs.limits import release_lease, renew_lease
from pypsa_app.backend.services.runs.status import (
    REASON_NO_WORKER,
    REASON_RECORD_LOST,
    REASON_TIMED_OUT,
    REASON_WORKER_LOST,
    TERMINAL_STATUSES,
    bump_heartbeat,
    coarse_from_prefect_state,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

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
# Comfortably above the run flow's own bump interval (its MONITOR_INTERVAL,
# ~2s) so a couple of missed ticks are not a false alarm.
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

    A missing flow run past the lag with a fresh heartbeat reads as whatever
    the row's own status already is, not CRASHED, regardless of whether
    that is RUNNING or QUEUED: that state is exactly "an adoption flow is
    monitoring it under its own flow-run id" (a QUEUED row heartbeats too,
    while it waits on its project's lock or a VM slot), and reading it as
    healthy is what stops re-dispatching adoption, or crashing a live wait,
    every pass.
    """
    if flow_run is None:
        age = utcnow() - (run.created_at or utcnow())
        if age < _SUBMIT_VISIBILITY_LAG:
            return None
        if not _heartbeat_stale(run, None):
            return run.status
        return RunStatus.CRASHED
    if flow_run.state_type is None:
        return None
    return coarse_from_prefect_state(flow_run.state_type)


def _naive_utc(value: datetime | None) -> datetime | None:
    """Strip a Prefect timestamp's tzinfo, matching the row's naive-UTC columns."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _heartbeat_stale(run: Run, flow_run: FlowRun | None) -> bool:
    """True when a row's worker has gone silent past the stale threshold.

    Falls back through ``heartbeat_at``, then the flow run's own
    ``start_time``, then ``started_at``, then ``created_at`` for a row that
    has not had a chance to bump its own heartbeat yet. The ``start_time``
    step closes the window where a row sat SCHEDULED past
    ``_HEARTBEAT_STALE``, its flow just started, and a tick lands before the
    flow's first bump — falling straight through to ``started_at``/
    ``created_at`` there would misread a brand new flow as a dead worker.
    """
    last_seen = (
        run.heartbeat_at
        or _naive_utc(flow_run.start_time if flow_run is not None else None)
        or run.started_at
        or run.created_at
        or utcnow()
    )
    return utcnow() - last_seen > _HEARTBEAT_STALE


def _fresh_heartbeat(run: Run, now: datetime) -> bool:
    """True when ``run.heartbeat_at`` alone (no fallback) is within the stale
    window — a row's own proof of life, not a guess from when it was created."""
    return run.heartbeat_at is not None and now - run.heartbeat_at <= _HEARTBEAT_STALE


class _Outcome(NamedTuple):
    """What one row's reconcile pass decided."""

    fresh_terminal: bool  # fire the callback
    cancel_flow_run: bool  # ask Prefect to cancel the still-live flow run
    probe_adoption: bool = False  # worker looks gone, probe the job before crashing


class _AdoptionCandidate(NamedTuple):
    """A row whose worker looks gone, held for the probe step.

    ``workdir``/``backend_id`` are None when the row has no project or backend
    left to probe through, which the probe step reads as dead. ``lease_id`` is
    the row's own stored ``concurrency_lease_id``, renewed before adoption is
    dispatched so the resumed flow gets a full lease window.
    """

    run_id: uuid.UUID
    workdir: str | None
    backend_id: uuid.UUID | None
    lease_id: uuid.UUID | None


def _worker_alive(rows: Sequence[Run]) -> bool:
    """True when any re-selected non-terminal row's own heartbeat is fresh.

    Only ``heartbeat_at`` counts, unlike ``_heartbeat_stale``'s
    ``flow_run.start_time``/started_at/created_at fallback chain. A row that
    has merely just started is not proof that a worker is out there for some
    *other*, still-queued run. Any non-terminal status counts, not just
    RUNNING: a QUEUED row heartbeats too now, while it waits on its project's
    lock or a VM slot.
    """
    now = utcnow()
    return any(_fresh_heartbeat(row, now) for row in rows)


def _reconcile_row(
    run: Run, flow_run: FlowRun | None, *, worker_alive: bool
) -> _Outcome:
    """Apply one row's forward-only transition, forcing a stuck run terminal.

    Four forced-terminal rules apply in order before the forward-only check,
    first match wins, setting ``status``, ``status_reason`` and
    ``completed_at`` together.

    1. Prefect reporting RUNNING with a stale heartbeat means the worker looks
       gone: no write, ``probe_adoption`` — the probe step decides between
       re-adoption and CRASHED ``REASON_WORKER_LOST``. Its guard reads the
       Prefect-derived status, not the row's, so it also covers a QUEUED row
       whose flow is RUNNING (waiting on its project's lock or a VM slot) but
       has stopped heartbeating. Checked first so a dead worker reads as
       crashed, not timed out.
    2. QUEUED past ``run_max_queue_age`` with no run in this pass's own batch
       heartbeating (``worker_alive``, which already counts this row's own
       heartbeat) becomes FAILED, ``REASON_NO_WORKER``.
    3. RUNNING with a ``started_at`` past ``run_max_duration`` becomes FAILED,
       ``REASON_TIMED_OUT``. Skipped while ``started_at`` is unset, an HPC
       wrapper whose job is still PENDING on the cluster.
    4. A flow run missing past the submit-visibility lag with a stale
       heartbeat: on a RUNNING row the worker looks gone, so
       ``probe_adoption`` again; on a QUEUED row it becomes CRASHED,
       ``REASON_RECORD_LOST``, with no cancellation and no probe — nothing
       ever launched a job to probe. A fresh heartbeat instead reads as
       whatever the row's own status already is (``_coarse_status``), never
       reaching this rule at all.

    After the forced rules, a forward step blocks Prefect's own RUNNING (or
    CANCELLING, also mapped to RUNNING) from ever promoting a QUEUED row: a
    run waiting on its project's lock or a VM slot has a Prefect flow that is
    genuinely running, but the row itself stays QUEUED until its own
    ``launch`` writes RUNNING. Only a terminal mapped status (forced above,
    or Prefect itself reporting one) moves a QUEUED row.

    Anything else keeps its status as Prefect reported it, or as blocked by
    the forward-only check, with no reason and no cancellation.
    """
    now = utcnow()
    new_status = _coarse_status(run, flow_run)
    reason: str | None = None
    cancel = False

    if new_status is RunStatus.RUNNING and _heartbeat_stale(run, flow_run):
        return _Outcome(
            fresh_terminal=False, cancel_flow_run=False, probe_adoption=True
        )
    if (
        run.status is RunStatus.QUEUED
        and new_status is RunStatus.QUEUED
        and run.created_at is not None
        and now - run.created_at > timedelta(seconds=settings.run_max_queue_age)
        and not worker_alive
    ):
        new_status = RunStatus.FAILED
        reason = REASON_NO_WORKER
        cancel = True
    elif (
        new_status is RunStatus.RUNNING
        and run.started_at is not None
        and now - run.started_at > timedelta(seconds=settings.run_max_duration)
    ):
        new_status = RunStatus.FAILED
        reason = REASON_TIMED_OUT
        cancel = True
    elif flow_run is None and new_status is RunStatus.CRASHED:
        if run.status is RunStatus.RUNNING:
            return _Outcome(
                fresh_terminal=False, cancel_flow_run=False, probe_adoption=True
            )
        reason = REASON_RECORD_LOST

    if new_status is RunStatus.RUNNING and run.status is RunStatus.QUEUED:
        new_status = RunStatus.QUEUED

    if new_status is None or not _advances(run.status, new_status):
        return _Outcome(fresh_terminal=False, cancel_flow_run=False)

    run.status = new_status
    if reason is not None:
        run.status_reason = reason
    fresh_terminal = new_status in TERMINAL_STATUSES
    if fresh_terminal and run.completed_at is None:
        run.completed_at = utcnow()
    return _Outcome(fresh_terminal=fresh_terminal, cancel_flow_run=cancel)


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
) -> tuple[list[PendingCallback], list[uuid.UUID], list[_AdoptionCandidate]]:
    """Write the reconciled rows, run off the event loop by the caller.

    Re-selects the rows fresh rather than trusting the caller's earlier read:
    a row a flow itself settled between that select and this write must be
    excluded here (the ``notin_`` below), or this would clobber it and fire a
    second, duplicate callback on top of the flow's own.

    ``worker_alive`` is computed once, up front, from this same re-selected
    batch before any row in it is mutated. A RUNNING row this same pass is
    about to CRASH for a stale heartbeat still counts as not alive for a
    QUEUED row's own check, since it was never actually alive by the time
    this pass started.

    Returns the callbacks alongside the ids whose flow run a forced rule
    wants cancelled, so the caller can ask Prefect after this write has
    committed, and the adoption candidates whose worker looks gone, for the
    probe step that runs after it.
    """
    db = new_session()
    try:
        rows = db.scalars(
            select(Run).where(Run.id.in_(ids), Run.status.notin_(TERMINAL_STATUSES))
        ).all()
        worker_alive = _worker_alive(rows)
        due_callback: list[Run] = []
        to_cancel: list[uuid.UUID] = []
        to_probe: list[_AdoptionCandidate] = []
        for row in rows:
            outcome = _reconcile_row(row, by_id.get(row.id), worker_alive=worker_alive)
            if outcome.fresh_terminal:
                due_callback.append(row)
            if outcome.cancel_flow_run:
                to_cancel.append(row.id)
            if outcome.probe_adoption:
                to_probe.append(
                    _AdoptionCandidate(
                        run_id=row.id,
                        workdir=(
                            str(project_dir(row.project))
                            if row.project is not None
                            else None
                        ),
                        backend_id=row.backend_id,
                        lease_id=row.concurrency_lease_id,
                    )
                )
        db.commit()
        callbacks = [
            cb
            for run in due_callback
            if (cb := pending_callback(run.id, run.status, run.callback_url))
        ]
        return callbacks, to_cancel, to_probe
    finally:
        db.close()


def _probe_candidates(
    candidates: list[_AdoptionCandidate],
) -> tuple[list[_AdoptionCandidate], list[uuid.UUID]]:
    """Split the candidates into (adoptable, dead) by asking their backends.

    Blocking (sync compute backends), run off the event loop by the caller.
    Any successful status response — ``queued``, ``running`` or ``exited``
    alike — means adoptable: an exited job still needs its final drain and
    finalize, which the adoption flow does. Dead means *proven* gone: a
    ``JobNotFoundError``, or a candidate with no workdir or backend row left
    to probe through. Any other failure (a backend still booting after the
    very restart that made the heartbeat stale) proves nothing about the
    process, so the row is left untouched — its heartbeat stays stale and the
    next pass probes again. ``compute_backend_for`` is reached as a module
    attribute so a test's patched registry covers the probe too.

    Adoptable candidates carry their own ``lease_id`` along, so the caller can
    renew it before dispatching adoption.
    """
    adoptable: list[_AdoptionCandidate] = []
    dead: list[uuid.UUID] = []
    for candidate in candidates:
        if candidate.workdir is None or candidate.backend_id is None:
            dead.append(candidate.run_id)
            continue
        with new_session() as db:
            backend_row = db.get(ComputeBackendRow, candidate.backend_id)
        if backend_row is None:
            dead.append(candidate.run_id)
            continue
        try:
            backend = backend_registry.compute_backend_for(backend_row)
            backend.status(str(candidate.run_id), candidate.workdir)
        except JobNotFoundError:
            dead.append(candidate.run_id)
        except Exception:
            logger.warning(
                "Adoption probe for run %s failed, retrying next pass",
                candidate.run_id,
                exc_info=True,
            )
        else:
            adoptable.append(candidate)
    return adoptable, dead


def _force_worker_lost(
    run_ids: list[uuid.UUID],
) -> tuple[list[PendingCallback], list[uuid.UUID]]:
    """Crash the dead-probe rows, re-selecting each fresh first.

    The same non-terminal re-check as ``_apply_updates``: a row the flow (or a
    route) settled between the probe and this write is left alone rather than
    clobbered with a duplicate callback. A row's stored ``concurrency_lease_id``
    is cleared in this same write, and released (best-effort) after the
    commit — a proven-dead job holds no slots worth keeping.
    """
    db = new_session()
    try:
        rows = db.scalars(
            select(Run).where(Run.id.in_(run_ids), Run.status.notin_(TERMINAL_STATUSES))
        ).all()
        lease_ids = [
            row.concurrency_lease_id
            for row in rows
            if row.concurrency_lease_id is not None
        ]
        for row in rows:
            row.status = RunStatus.CRASHED
            row.status_reason = REASON_WORKER_LOST
            if row.completed_at is None:
                row.completed_at = utcnow()
            row.concurrency_lease_id = None
        db.commit()
        callbacks = [
            cb
            for row in rows
            if (cb := pending_callback(row.id, row.status, row.callback_url))
        ]
        crashed_ids = [row.id for row in rows]
    finally:
        db.close()
    for lease_id in lease_ids:
        release_lease(lease_id)
    return callbacks, crashed_ids


async def reconcile_runs() -> list[PendingCallback]:
    """One reconciliation pass over every non-terminal run.

    Three steps, none of them holding a DB session across the Prefect API
    call: select the ids (thread), read their flow runs (this coroutine, no
    session open), write the result back (thread, re-checking each row fresh).
    Returns the callbacks the caller sends once this has returned, so a slow
    or unreachable listener never pins a pooled connection.

    A forced-terminal row's flow run still needs asking Prefect to cancel it
    afterwards. That is what makes the flows' own ``finally`` paths actually
    kill the snakemake process group (local) or cancel the remote job (HPC).
    Best-effort and isolated per id, one unreachable Prefect never drops the
    callbacks already written, nor stops the rest of the ids from being asked.

    Worker-lost rows are not crashed on sight: the probe step asks each one's
    compute backend whether the job is still there. A live job's stored lease
    is renewed first, so the adoption flow it dispatches gets a full lease
    window to resume monitoring in — a renewal returning False (the lease
    already lapsed) or raising is only logged at WARNING, since the adoption
    flow's own fallback (``_acquire_or_take_over`` in ``tasks/run_flow.py``)
    acquires a fresh lease when the stored one is gone. The adoption flow is
    then dispatched and the row's
    heartbeat bumped (so the stale rule stays quiet for a full window; if the
    adoption flow itself dies, the heartbeat goes stale again and the next
    pass retries — self-healing, no in-process dedupe state). A dead job is
    forced CRASHED in a second write pass, releasing its stored lease. A
    dispatch failure only logs: the row stays for the next pass.
    """
    ids = await asyncio.to_thread(_select_non_terminal_ids)
    if not ids:
        return []
    by_id = await _read_flow_runs(ids)
    callbacks, to_cancel, to_probe = await asyncio.to_thread(_apply_updates, ids, by_id)
    for run_id in to_cancel:
        try:
            await cancel_prefect_run(run_id)
        except Exception:
            logger.warning(
                "Failed to cancel flow run for forced-terminal run %s",
                run_id,
                exc_info=True,
            )

    if to_probe:
        adoptable, dead = await asyncio.to_thread(_probe_candidates, to_probe)
        if dead:
            dead_callbacks, dead_cancels = await asyncio.to_thread(
                _force_worker_lost, dead
            )
            callbacks.extend(dead_callbacks)
            for run_id in dead_cancels:
                try:
                    await cancel_prefect_run(run_id)
                except Exception:
                    logger.warning(
                        "Failed to cancel flow run for forced-terminal run %s",
                        run_id,
                        exc_info=True,
                    )
        for candidate in adoptable:
            if candidate.lease_id is not None:
                try:
                    renewed = await asyncio.to_thread(renew_lease, candidate.lease_id)
                    if not renewed:
                        logger.warning(
                            "Lease %s for run %s was already gone before adoption "
                            "dispatch, adoption will acquire a fresh one",
                            candidate.lease_id,
                            candidate.run_id,
                        )
                except Exception:
                    logger.warning(
                        "Failed to renew lease %s for run %s before adoption "
                        "dispatch, adoption will acquire a fresh one",
                        candidate.lease_id,
                        candidate.run_id,
                        exc_info=True,
                    )
            try:
                await dispatch_adoption(candidate.run_id)
            except Exception:
                logger.warning(
                    "Failed to dispatch adoption for run %s",
                    candidate.run_id,
                    exc_info=True,
                )
                continue
            logger.info("Dispatched adoption for run %s", candidate.run_id)
            await asyncio.to_thread(bump_heartbeat, candidate.run_id)
    return callbacks


__all__ = ["reconcile_runs"]
