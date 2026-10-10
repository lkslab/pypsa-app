"""Prefect-state reconciliation: the crash net for non-terminal runs.

Every run executes as one Prefect flow run whose id is ``Run.id`` (local
in-process, HPC through the same flow's compute-backend seam), and that flow
writes its own terminal snapshot and fires its own callback on a fresh
terminal transition (``tasks/run_flow.py``). So on a healthy day this poller
finds nothing to do: its job is the failure a flow cannot
report about itself — the worker got SIGKILLed, the flow died between the
row's insert and its own first write, Prefect lost the flow run outright, or
a run got stuck queued past ``settings.run_max_queue_age`` with no worker in
sight, or stuck running past ``settings.run_max_duration`` (the last two are
``sweep_stuck_runs``, which one replica at a time runs). It never mirrors logs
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

Safe under concurrent replicas: a pass leases its due rows through
``claims.claim_due`` on ``Run.next_check_at`` before reading Prefect, so the
adoption probe, lease renewal and dispatch run once per row, and the global
sweep holds an advisory lock.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, timedelta
from typing import TYPE_CHECKING, NamedTuple

from prefect import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
from sqlalchemy import exists, select

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from prefect.client.schemas.objects import FlowRun
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback

from pypsa_app.backend.claims import (
    SweepLock,
    claim_due_leases,
    db_now,
    renew_claim,
    try_advisory_xact_lock,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import ComputeBackendRow, Run, RunStatus, utcnow
from pypsa_app.backend.services.runs import backend_registry
from pypsa_app.backend.services.runs.compute import JobNotFoundError
from pypsa_app.backend.services.runs.control import cancel_prefect_run, stop_job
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
    transition,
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

# How long a RUNNING row can go without a heartbeat before its worker is
# presumed dead. Prefect itself has no idea: a SIGKILLed worker leaves its
# flow run RUNNING forever (Prefect 3 runners heartbeat nothing back by
# default), so this app-level signal is the only thing that ever catches it.
# Comfortably above the run flow's own bump interval (its MONITOR_INTERVAL,
# ~2s) so a couple of missed ticks are not a false alarm.
_HEARTBEAT_STALE = timedelta(seconds=120)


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


class _Decision(NamedTuple):
    """What one row's reconcile pass decided. Nothing is written yet."""

    target: RunStatus | None  # terminal when set, None means leave the row
    reason: str | None = None
    stop_job: bool = False  # best-effort backend cancel after commit
    release_lease: bool = False  # release the row's stored lease after commit
    probe_adoption: bool = False  # worker looks gone, probe before crashing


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


def _reconcile_row(run: Run, flow_run: FlowRun | None) -> _Decision:
    """Decide one row's move, forcing a stuck run terminal. Writes nothing.

    Two forced-terminal rules apply in order, first match wins. Queue age and
    max duration are not row decisions: ``sweep_stuck_runs`` owns them.

    1. Prefect reporting RUNNING with a stale heartbeat means the worker looks
       gone: ``probe_adoption``, and the probe step decides between
       re-adoption and CRASHED ``REASON_WORKER_LOST``. Its guard reads the
       Prefect-derived status, not the row's, so it also covers a QUEUED row
       whose flow is RUNNING (waiting on its project's lock or a VM slot) but
       has stopped heartbeating. Checked first so a dead worker reads as
       crashed, not timed out.
    2. A flow run missing past the submit-visibility lag with a stale
       heartbeat: on a RUNNING row the worker looks gone, so
       ``probe_adoption`` again; on a QUEUED row it becomes CRASHED,
       ``REASON_RECORD_LOST``, with no cancellation and no probe, since
       nothing launched a job. A fresh heartbeat instead reads as
       whatever the row's own status already is (``_coarse_status``), never
       reaching this rule at all.

    After the forced rules, only a terminal status Prefect reports moves a row,
    stopping its job and releasing its lease. Prefect's RUNNING (or CANCELLING)
    never promotes a QUEUED row, since one waiting on a lock or VM slot has a
    running flow. Only its own ``launch`` writes RUNNING.
    """
    new_status = _coarse_status(run, flow_run)

    worker_gone = (
        new_status is RunStatus.RUNNING and _heartbeat_stale(run, flow_run)
    ) or (
        flow_run is None
        and new_status is RunStatus.CRASHED
        and run.status is RunStatus.RUNNING
    )
    if worker_gone:
        return _Decision(None, probe_adoption=True)
    if new_status is None or new_status not in TERMINAL_STATUSES:
        return _Decision(None)
    if flow_run is None:
        return _Decision(new_status, REASON_RECORD_LOST, release_lease=True)
    return _Decision(new_status, stop_job=True, release_lease=True)


def _lease() -> timedelta:
    """The lease a pass holds on its rows, three intervals."""
    return timedelta(seconds=3 * settings.run_sync_interval)


def _claim_due_ids() -> dict[uuid.UUID, datetime]:
    """Lease the due non-terminal rows, committed, as ``{id: lease token}``.

    Blocking, run off the loop. The lease is long (three intervals) but a slow
    pass can still outlive it, so ``_hold`` re-confirms it before each row's
    side effect; the pass shortens it in ``_restamp`` once it is done.
    """
    with new_session() as db:
        return claim_due_leases(
            db,
            Run.next_check_at,
            Run.status.notin_(TERMINAL_STATUSES),
            lease=_lease(),
        )


def _hold(run_id: uuid.UUID, tokens: dict[uuid.UUID, datetime]) -> bool:
    """Re-assert this pass's lease on a row before acting on it.

    False, and the row is dropped from ``tokens``, when another instance has
    claimed it since: the lease lapsed mid-pass, and acting anyway would repeat
    that instance's probe, renewal and dispatch.
    """
    token = tokens.get(run_id)
    if token is None:
        return False
    with new_session() as db:
        renewed = renew_claim(db, Run.next_check_at, run_id, token, _lease())
    if renewed is None:
        tokens.pop(run_id, None)
        logger.warning("Lost the reconcile lease on run %s, skipping it", run_id)
        return False
    tokens[run_id] = renewed
    return True


def _restamp(tokens: dict[uuid.UUID, datetime]) -> None:
    """Make the finished pass's rows due again half an interval from now.

    Guarded per row, so a row another instance has since claimed keeps its lease.
    """
    lease = timedelta(seconds=0.5 * settings.run_sync_interval)
    with new_session() as db:
        for run_id, token in tokens.items():
            renew_claim(db, Run.next_check_at, run_id, token, lease)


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


class _Applied(NamedTuple):
    """What ``_apply_updates`` hands back for the post-commit steps."""

    callbacks: list[PendingCallback]
    to_stop: list[uuid.UUID]  # jobs to stop
    to_release: list[uuid.UUID]  # stored leases to release
    to_probe: list[_AdoptionCandidate]


def _apply_updates(ids: list[uuid.UUID], by_id: dict[uuid.UUID, FlowRun]) -> _Applied:
    """Write the reconciled rows, run off the event loop by the caller.

    Re-selects the rows fresh and writes each decision through ``transition``.
    A row settled since the caller's read loses the guard and gets no callback,
    stop or release. The lease id is read before the write, which clears it.
    """
    db = new_session()
    try:
        rows = db.scalars(
            select(Run).where(Run.id.in_(ids), Run.status.notin_(TERMINAL_STATUSES))
        ).all()
        out = _Applied([], [], [], [])
        for row in rows:
            decision = _reconcile_row(row, by_id.get(row.id))
            if decision.probe_adoption:
                out.to_probe.append(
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
            if decision.target is None:
                continue
            run_id = row.id
            lease_id = row.concurrency_lease_id
            won = transition(
                db,
                run_id,
                decision.target,
                reason=decision.reason,
            )
            if won is None:
                continue
            if won.callback is not None:
                out.callbacks.append(won.callback)
            if decision.stop_job:
                out.to_stop.append(run_id)
            if decision.release_lease and lease_id is not None:
                out.to_release.append(lease_id)
        db.commit()
        return out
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
) -> tuple[list[PendingCallback], list[uuid.UUID], list[uuid.UUID]]:
    """Crash the dead-probe rows through ``transition``.

    A row settled between the probe and this write loses the guard. Returns
    the callbacks, the crashed ids and their lease ids (read before the write
    clears them) for the caller to act on after the commit.
    """
    db = new_session()
    try:
        rows = db.scalars(
            select(Run).where(Run.id.in_(run_ids), Run.status.notin_(TERMINAL_STATUSES))
        ).all()
        callbacks: list[PendingCallback] = []
        crashed_ids: list[uuid.UUID] = []
        lease_ids: list[uuid.UUID] = []
        for row in rows:
            run_id = row.id
            lease_id = row.concurrency_lease_id
            won = transition(db, run_id, RunStatus.CRASHED, reason=REASON_WORKER_LOST)
            if won is None:
                continue
            crashed_ids.append(run_id)
            if won.callback is not None:
                callbacks.append(won.callback)
            if lease_id is not None:
                lease_ids.append(lease_id)
        db.commit()
    finally:
        db.close()
    return callbacks, crashed_ids, lease_ids


async def _after_commit(
    to_cancel: list[uuid.UUID],
    to_stop: list[uuid.UUID],
    to_release: list[uuid.UUID],
) -> None:
    """Cancel flow runs, stop jobs, release leases. One failure never drops the rest."""
    for run_id in to_cancel:
        try:
            await cancel_prefect_run(run_id)
        except Exception:
            logger.warning(
                "Failed to cancel flow run for forced-terminal run %s",
                run_id,
                exc_info=True,
            )
    for run_id in to_stop:
        try:
            await asyncio.to_thread(stop_job, run_id)
        except Exception:
            logger.warning(
                "Failed to stop job for forced-terminal run %s",
                run_id,
                exc_info=True,
            )
    for lease_id in to_release:
        try:
            await asyncio.to_thread(release_lease, lease_id)
        except Exception:
            logger.warning(
                "Failed to release lease %s for a forced-terminal run",
                lease_id,
                exc_info=True,
            )


def _sweep_stuck(db: Session) -> tuple[_Applied, list[uuid.UUID]]:
    """Fail queue-aged and over-long rows through ``transition``, one transaction.

    Returns the post-commit lists and the Prefect flow runs to cancel, lease
    ids read before the write clears them.
    """
    out = _Applied([], [], [], [])
    to_cancel: list[uuid.UUID] = []
    fresh = Run.heartbeat_at >= db_now(-_HEARTBEAT_STALE)
    non_terminal = Run.status.notin_(TERMINAL_STATUSES)

    queue_cutoff = db_now(-timedelta(seconds=settings.run_max_queue_age))
    candidates: list[tuple[Run, RunStatus, str, bool]] = []
    if not db.scalar(select(exists().where(non_terminal, fresh))):
        candidates += [
            (row, RunStatus.QUEUED, REASON_NO_WORKER, False)
            for row in db.scalars(
                select(Run).where(
                    Run.status == RunStatus.QUEUED,
                    Run.created_at < queue_cutoff,
                    Run.heartbeat_at.is_(None),
                )
            )
        ]
    duration_cutoff = db_now(-timedelta(seconds=settings.run_max_duration))
    candidates += [
        (row, RunStatus.RUNNING, REASON_TIMED_OUT, True)
        for row in db.scalars(
            select(Run).where(
                Run.status == RunStatus.RUNNING,
                Run.started_at < duration_cutoff,
                fresh,
            )
        )
    ]
    for row, only_from, reason, stop in candidates:
        run_id = row.id
        lease_id = row.concurrency_lease_id
        won = transition(
            db, run_id, RunStatus.FAILED, reason=reason, only_from=only_from
        )
        if won is None:
            continue
        if won.callback is not None:
            out.callbacks.append(won.callback)
        to_cancel.append(run_id)
        if stop:
            out.to_stop.append(run_id)
        elif lease_id is not None:
            out.to_release.append(lease_id)
    return out, to_cancel


def _sweep_locked() -> tuple[_Applied, list[uuid.UUID]] | None:
    """Run the sweep while holding the advisory lock, None when another holds it."""
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.RUN_LIMITS):
            return None
        result = _sweep_stuck(db)
        db.commit()
        return result


async def sweep_stuck_runs() -> list[PendingCallback]:
    """Fail QUEUED rows past the queue age cap and RUNNING rows past the duration cap.

    One replica at a time: the pass holds ``SweepLock.RUN_LIMITS`` for its
    transaction and is a no-op when another holds it. Reads the row status in
    the DB, not Prefect's, and writes through ``transition`` so whichever writer
    lands first wins.

    Queue age applies only while no non-terminal run anywhere has a fresh
    ``heartbeat_at``: a heartbeating run proves a worker is out there. Only a
    row that never heartbeated is swept (its flow never started); one that
    heartbeated and went stale stays with the adoption probe. No job
    exists, so only the lease is released. Max duration applies to RUNNING rows
    with a started_at past the cap and a fresh heartbeat, so a stale one stays
    with ``reconcile_runs``' adoption probe and reads crashed, not timed out.
    The live flow keeps the lease of a timed-out row and releases it itself,
    its job is stopped. Both cancel the Prefect flow run after the commit.
    """
    swept = await asyncio.to_thread(_sweep_locked)
    if swept is None:
        return []
    applied, to_cancel = swept
    await _after_commit(to_cancel, applied.to_stop, applied.to_release)
    return applied.callbacks


async def reconcile_runs() -> list[PendingCallback]:
    """One reconciliation pass over the due non-terminal runs.

    Claim the due rows first (thread, committed lease, so a concurrent replica
    skips them), then no DB session spans the Prefect API call: read the flow
    runs (this coroutine, no session open), write the result back (thread,
    re-checking each row fresh). The claimed rows are re-stamped due half an
    interval out however the pass ends.
    Returns the callbacks the caller sends once this has returned, so a slow
    or unreachable listener never pins a pooled connection.

    After the commit, a won forced-terminal row gets its flow run cancelled,
    job stopped and lease released, per its decision. Each step is best-effort
    and isolated per id.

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
    forced CRASHED in a second write pass, which stops its job and releases its
    stored lease. A dispatch failure only logs: the row stays for the next pass.
    """
    tokens = await asyncio.to_thread(_claim_due_ids)
    if not tokens:
        return []
    try:
        return await _reconcile_claimed(tokens)
    finally:
        await asyncio.to_thread(_restamp, tokens)


async def _reconcile_claimed(
    tokens: dict[uuid.UUID, datetime],
) -> list[PendingCallback]:
    """The body of one pass over rows this instance has leased.

    ``tokens`` maps each row to the lease stamp it holds, and is updated as the
    pass re-confirms leases: a row whose lease another instance took mid-pass is
    dropped and never probed, renewed or dispatched here.
    """
    ids = list(tokens)
    by_id = await _read_flow_runs(ids)
    applied = await asyncio.to_thread(_apply_updates, ids, by_id)
    callbacks = applied.callbacks
    await _after_commit([], applied.to_stop, applied.to_release)

    if applied.to_probe:
        adoptable: list[_AdoptionCandidate] = []
        dead: list[uuid.UUID] = []
        for probed in applied.to_probe:
            if not await asyncio.to_thread(_hold, probed.run_id, tokens):
                continue
            found_adoptable, found_dead = await asyncio.to_thread(
                _probe_candidates, [probed]
            )
            adoptable += found_adoptable
            dead += found_dead
        if dead:
            dead_callbacks, crashed, lease_ids = await asyncio.to_thread(
                _force_worker_lost, dead
            )
            callbacks.extend(dead_callbacks)
            await _after_commit(crashed, crashed, lease_ids)
        for candidate in adoptable:
            if not await asyncio.to_thread(_hold, candidate.run_id, tokens):
                continue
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


__all__ = ["reconcile_runs", "sweep_stuck_runs"]
