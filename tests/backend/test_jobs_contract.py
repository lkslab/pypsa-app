"""The jobs contract over the real engine: claim, groups, leases, cancel, prune."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
)
from pypsa_app.backend.services.agent.turn_begin import begin_turn
from pypsa_app.backend.settings import JOB_KINDS, JobKind
from pypsa_app.worker import reaper
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

WORKER = uuid.uuid4()
OTHER = uuid.uuid4()
LEASE = jobs.LEASE["run"]


def _enqueue(
    db: Session, kind: JobKind = "run", group: str | None = None, age: int = 0
) -> Job:
    job = jobs.enqueue(db, kind, uuid.uuid4(), group_key=group)
    db.flush()
    db.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(created_at=db_now(timedelta(seconds=-age)))
    )
    db.commit()
    return job


def _claim(db: Session, who: uuid.UUID = WORKER, kinds: tuple[JobKind, ...] = ("run",)):
    return claim_job(db, kinds=kinds, claimed_by=who)


def _expire(db: Session, job_id: uuid.UUID) -> None:
    db.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(lease_until=db_now(-timedelta(seconds=1)))
    )
    db.commit()


def test_claim_takes_oldest_due_row_of_listed_kind(engine_db) -> None:
    _enqueue(engine_db, "clone", age=500)
    newer = _enqueue(engine_db, age=10)
    oldest = _enqueue(engine_db, age=100)
    first = _claim(engine_db)
    assert first is not None
    assert first.id == oldest.id
    assert first.claimed_by == WORKER
    assert first.attempts == 1
    assert first.lease_until is not None
    second = _claim(engine_db)
    assert second is not None
    assert second.id == newer.id
    assert _claim(engine_db) is None
    assert _claim(engine_db, kinds=("clone",)) is not None


def test_the_lease_table_covers_every_job_kind() -> None:
    assert set(jobs.LEASE) == set(JOB_KINDS)


@pytest.mark.parametrize(
    ("kind", "low", "high"),
    [
        ("turn", 25, 35),
        ("run", 55, 65),
        ("delivery", 25, 35),
        ("settle", 55, 65),
        ("clone", 55, 65),
    ],
)
def test_a_claim_leases_for_its_kinds_duration(engine_db, kind, low, high) -> None:
    _enqueue(engine_db, kind)
    claimed = _claim(engine_db, kinds=(kind,))
    assert claimed is not None
    assert claimed.lease_until is not None
    remaining = claimed.lease_until - engine_db.scalar(select(db_now()))
    assert low <= remaining.total_seconds() <= high


def test_claim_leaves_excluded_ids_out_of_the_candidates(engine_db) -> None:
    lapsed = _enqueue(engine_db, age=100)
    other = _enqueue(engine_db, age=10)
    assert _claim(engine_db).id == lapsed.id
    _expire(engine_db, lapsed.id)
    again = claim_job(engine_db, kinds=("run",), claimed_by=WORKER, exclude=[lapsed.id])
    assert again is not None
    assert again.id == other.id
    assert (
        claim_job(engine_db, kinds=("run",), claimed_by=WORKER, exclude=[lapsed.id])
        is None
    )
    assert _claim(engine_db).id == lapsed.id


def test_held_group_excludes_siblings_until_done(engine_db) -> None:
    first = _enqueue(engine_db, group="g", age=10)
    sibling = _enqueue(engine_db, group="g", age=5)
    free = _enqueue(engine_db, group=None, age=1)
    assert _claim(engine_db).id == first.id
    assert _claim(engine_db).id == free.id
    assert _claim(engine_db) is None
    assert jobs.mark_done(engine_db, "run", first.ref_id)
    engine_db.commit()
    assert _claim(engine_db).id == sibling.id


def test_expired_lease_is_reclaimed_and_group_stays_excluded(engine_db) -> None:
    held = _enqueue(engine_db, group="g", age=10)
    _enqueue(engine_db, group="g", age=5)
    assert _claim(engine_db).id == held.id
    assert _claim(engine_db, OTHER) is None
    _expire(engine_db, held.id)
    again = _claim(engine_db, OTHER)
    assert again is not None
    assert again.id == held.id
    assert again.claimed_by == OTHER
    assert again.attempts == 2
    assert _claim(engine_db) is None


def test_release_makes_row_claimable_at_once(engine_db) -> None:
    job = _enqueue(engine_db)
    assert _claim(engine_db).id == job.id
    assert _claim(engine_db, OTHER) is None
    assert jobs.release(engine_db, [job.id], OTHER) == 0
    assert jobs.release(engine_db, [job.id], WORKER) == 1
    assert _claim(engine_db, OTHER).id == job.id


def test_a_handover_release_gives_the_attempt_back(engine_db) -> None:
    job = _enqueue(engine_db)
    assert _claim(engine_db).attempts == 1
    assert jobs.release(engine_db, [job.id], WORKER, handover=True) == 1
    assert _claim(engine_db, OTHER).attempts == 1


def test_a_plain_release_keeps_the_attempt_counted(engine_db) -> None:
    job = _enqueue(engine_db)
    assert _claim(engine_db).attempts == 1
    assert jobs.release(engine_db, [job.id], WORKER) == 1
    assert _claim(engine_db, OTHER).attempts == 2


def test_a_handover_release_never_takes_attempts_below_zero(engine_db) -> None:
    job = _enqueue(engine_db)
    assert jobs.release(engine_db, [job.id], WORKER, handover=True) == 0
    engine_db.execute(
        update(Job).where(Job.id == job.id).values(claimed_by=WORKER, attempts=0)
    )
    engine_db.commit()
    assert jobs.release(engine_db, [job.id], WORKER, handover=True) == 1
    assert engine_db.scalar(select(Job.attempts).where(Job.id == job.id)) == 0


def test_claim_refuses_a_session_with_a_transaction_begun(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    _enqueue(engine_db)
    engine_db.execute(select(1))
    with pytest.raises(RuntimeError, match="no transaction begun"):
        _claim(engine_db)
    engine_db.rollback()


def test_the_claimed_row_reads_without_beginning_a_transaction(engine_db) -> None:
    _enqueue(engine_db)
    job = _claim(engine_db)
    assert job is not None
    assert (job.kind, job.attempts) == ("run", 1)
    assert not engine_db.in_transaction()


def test_renew_returns_cancel_flag_and_none_when_lost(engine_db) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    assert jobs.renew(engine_db, job.id, WORKER, LEASE) is False
    jobs.request_cancel(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.renew(engine_db, job.id, WORKER, LEASE) is True
    assert jobs.renew(engine_db, job.id, OTHER, LEASE) is None
    _expire(engine_db, job.id)
    assert jobs.renew(engine_db, job.id, WORKER, LEASE) is None
    assert _claim(engine_db, OTHER).id == job.id
    assert jobs.renew(engine_db, job.id, WORKER, LEASE) is None
    jobs.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.renew(engine_db, job.id, OTHER, LEASE) is None


def test_reclaim_reacquires_a_lapsed_lease_only_for_its_holder(engine_db) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    _expire(engine_db, job.id)
    assert jobs.renew(engine_db, job.id, WORKER, LEASE) is None
    assert jobs.reclaim(engine_db, job.id, OTHER, LEASE) is False
    assert jobs.reclaim(engine_db, job.id, WORKER, LEASE) is True
    assert jobs.renew(engine_db, job.id, WORKER, LEASE) is False
    assert _claim(engine_db, OTHER) is None
    _expire(engine_db, job.id)
    assert _claim(engine_db, OTHER).id == job.id
    assert jobs.reclaim(engine_db, job.id, WORKER, LEASE) is False
    jobs.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.reclaim(engine_db, job.id, OTHER, LEASE) is False


def test_request_cancel_reports_held_only_for_live_lease(engine_db) -> None:
    assert jobs.request_cancel(engine_db, "run", uuid.uuid4()) == (False, False)
    job = _enqueue(engine_db)
    assert jobs.request_cancel(engine_db, "run", job.ref_id) == (True, False)
    engine_db.commit()
    _claim(engine_db)
    assert jobs.request_cancel(engine_db, "run", job.ref_id) == (True, True)
    engine_db.commit()
    _expire(engine_db, job.id)
    assert jobs.request_cancel(engine_db, "run", job.ref_id) == (True, False)
    engine_db.commit()
    assert jobs.open_job(engine_db, "run", job.ref_id).cancel_requested is True
    jobs.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.open_job(engine_db, "run", job.ref_id) is None
    assert jobs.request_cancel(engine_db, "run", job.ref_id) == (False, False)


def test_request_cancel_stores_the_reason(engine_db) -> None:
    job = _enqueue(engine_db)
    jobs.request_cancel(engine_db, "run", job.ref_id, reason="budget")
    engine_db.commit()
    assert jobs.open_job(engine_db, "run", job.ref_id).cancel_reason == "budget"


def test_one_open_row_per_kind_and_ref(engine_db) -> None:
    job = _enqueue(engine_db)
    jobs.enqueue(engine_db, "run", job.ref_id, group_key=None)
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()
    jobs.enqueue(engine_db, "clone", job.ref_id, group_key=None)
    engine_db.commit()
    jobs.mark_done(engine_db, "run", job.ref_id)
    jobs.enqueue(engine_db, "run", job.ref_id, group_key=None)
    engine_db.commit()


def test_prune_drops_old_done_jobs(engine_db) -> None:
    old_done = _enqueue(engine_db)
    fresh_done = _enqueue(engine_db)
    open_job = _enqueue(engine_db)
    for job in (old_done, fresh_done):
        jobs.mark_done(engine_db, "run", job.ref_id)
    engine_db.execute(
        update(Job)
        .where(Job.id == old_done.id)
        .values(done_at=db_now(-timedelta(days=2)))
    )
    assert jobs.prune(engine_db) == 1
    engine_db.commit()
    assert set(engine_db.scalars(select(Job.id))) == {fresh_done.id, open_job.id}


def test_concurrent_claimers_never_both_hold_one_group(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("two concurrent writers need postgres")
    rounds = 15
    for n in range(rounds):
        _enqueue(engine_db, group=f"g{n}", age=100)
        _enqueue(engine_db, group=f"g{n}", age=50)
    barrier = threading.Barrier(2)

    def claimer(who: uuid.UUID) -> int:
        won = 0
        with new_session() as db:
            barrier.wait()
            for _ in range(rounds):
                if claim_job(db, kinds=("run",), claimed_by=who) is not None:
                    won += 1
        return won

    with ThreadPoolExecutor(2) as pool:
        wins = [
            f.result()
            for f in (pool.submit(claimer, WORKER), pool.submit(claimer, OTHER))
        ]
    held = (
        engine_db.execute(
            select(Job.group_key).where(
                Job.claimed_by.is_not(None), Job.done_at.is_(None)
            )
        )
        .scalars()
        .all()
    )
    assert sum(wins) == len(held) == len(set(held))


def test_claim_takes_all_three_kinds(engine_db) -> None:
    kinds: tuple[JobKind, ...] = ("run", "clone", "turn")
    for kind in kinds:
        _enqueue(engine_db, kind)
    claimed = {_claim(engine_db, kinds=kinds).kind for _ in kinds}  # type: ignore[union-attr]
    assert claimed == set(kinds)
    assert _claim(engine_db, kinds=kinds) is None


# --- turn jobs carry their business row's liveness -----------------


def _turn_row(db: Session, status: MessageStatus, *, session=None) -> AgentMessage:
    if session is None:
        user = add_user(db)
        session = add_session(db, user, add_project(db, user))
    row = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": [{"type": "text", "text": "kept"}]},
        status=status,
    )
    db.add(row)
    db.flush()
    jobs.enqueue(db, "turn", row.id, group_key=f"session:{session.id}")
    db.commit()
    return row


def _lapse_lease(db: Session, kind: JobKind, ref_id: uuid.UUID) -> None:
    db.execute(
        update(Job)
        .where(Job.kind == kind, Job.ref_id == ref_id)
        .values(lease_until=db_now(-timedelta(seconds=1)))
    )
    db.commit()


def _done(db: Session, kind: JobKind, ref_id: uuid.UUID) -> bool:
    db.expire_all()
    job = db.scalars(select(Job).where(Job.kind == kind, Job.ref_id == ref_id)).one()
    return job.done_at is not None


def test_the_reaper_interrupts_a_stale_turn_job_with_parts_kept_and_closes_it(
    engine_db,
) -> None:
    row = _turn_row(engine_db, MessageStatus.STREAMING)
    _lapse_lease(engine_db, "turn", row.id)

    assert reaper.reap().turns == 1

    engine_db.expire_all()
    settled = engine_db.get(AgentMessage, row.id)
    assert settled is not None
    assert settled.status == MessageStatus.INTERRUPTED
    assert settled.parts["parts"][0]["text"] == "kept"
    assert _done(engine_db, "turn", row.id)


def test_a_reclaimed_streaming_turn_is_interrupted_not_rerun(engine_db) -> None:
    row = _turn_row(engine_db, MessageStatus.STREAMING)
    assert claim_job(engine_db, kinds=("turn",), claimed_by=WORKER) is not None

    assert begin_turn(row.id) is None

    engine_db.expire_all()
    settled = engine_db.get(AgentMessage, row.id)
    assert settled is not None
    assert settled.status == MessageStatus.INTERRUPTED
    assert settled.parts["parts"][0]["text"] == "kept"
    assert _done(engine_db, "turn", row.id)


@pytest.mark.parametrize("second", [MessageStatus.QUEUED, MessageStatus.STREAMING])
def test_one_open_turn_per_session_refuses_a_second_insert(
    engine_db, second: MessageStatus
) -> None:
    first = _turn_row(engine_db, MessageStatus.QUEUED)
    session = engine_db.get(AgentSession, first.session_id)

    with pytest.raises(IntegrityError):
        _turn_row(engine_db, second, session=session)
    engine_db.rollback()


@pytest.mark.parametrize(("kind", "sibling"), [("delivery", "turn"), ("settle", None)])
def test_a_rider_kind_waits_for_its_group_and_is_claimable_after(
    engine_db, kind: JobKind, sibling: JobKind | None
) -> None:
    group = f"session:{uuid.uuid4()}" if sibling else f"run:{uuid.uuid4()}"
    held = None
    if sibling:
        held = _enqueue(engine_db, sibling, group=group, age=10)
        assert _claim(engine_db, kinds=(sibling,)).id == held.id
    rider = _enqueue(engine_db, kind, group=group, age=5)
    if held is not None:
        assert _claim(engine_db, OTHER, kinds=(kind,)) is None
        assert jobs.mark_done(engine_db, sibling, held.ref_id)
        engine_db.commit()
    claimed = _claim(engine_db, OTHER, kinds=(kind,))
    assert claimed is not None
    assert claimed.id == rider.id


@pytest.mark.parametrize("kind", ["delivery", "settle"])
def test_an_expired_rider_lease_is_reclaimed_by_another_instance(
    engine_db, kind: JobKind
) -> None:
    job = _enqueue(engine_db, kind, group=f"g:{uuid.uuid4()}")
    assert _claim(engine_db, kinds=(kind,)).id == job.id
    assert _claim(engine_db, OTHER, kinds=(kind,)) is None
    _expire(engine_db, job.id)
    again = _claim(engine_db, OTHER, kinds=(kind,))
    assert again is not None
    assert again.id == job.id
    assert again.claimed_by == OTHER
    assert again.attempts == 2


def test_one_open_delivery_per_session(engine_db) -> None:
    session_id = uuid.uuid4()
    group = f"session:{session_id}"
    jobs.enqueue(engine_db, "delivery", session_id, group_key=group)
    engine_db.commit()
    jobs.enqueue(engine_db, "delivery", session_id, group_key=group)
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()


def _row(db: Session, job_id: uuid.UUID) -> Job:
    db.rollback()
    row = db.get(Job, job_id)
    db.expunge(row)
    db.rollback()
    return row


def _in(db: Session, when) -> float:
    seconds = (when - db.scalar(select(db_now()))).total_seconds()
    db.rollback()
    return seconds


def test_a_job_with_a_future_run_after_is_not_claimable_until_it_passes(
    engine_db,
) -> None:
    job = _enqueue(engine_db)
    engine_db.execute(
        update(Job).where(Job.id == job.id).values(run_after=db_now(timedelta(hours=1)))
    )
    engine_db.commit()
    assert _claim(engine_db) is None

    engine_db.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(run_after=db_now(timedelta(seconds=-1)))
    )
    engine_db.commit()
    assert _claim(engine_db) is not None


@pytest.mark.parametrize("kind", ["publish", "run", "fill"])
def test_backoff_doubles_from_thirty_seconds_and_caps_at_ten_minutes(kind) -> None:
    for attempts, base in [(1, 30), (2, 60), (3, 120), (5, 480), (6, 600), (12, 600)]:
        for _ in range(50):
            wait = jobs.backoff(kind, attempts).total_seconds()
            assert base * 0.9 <= wait <= base * 1.1


def test_fail_frees_the_claim_and_holds_the_job_back_by_its_backoff(engine_db) -> None:
    _enqueue(engine_db)
    claimed = _claim(engine_db)

    assert jobs.fail(engine_db, claimed.id, WORKER)

    row = _row(engine_db, claimed.id)
    assert (row.claimed_by, row.attempts, row.done_at) == (None, 1, None)
    assert 25 < _in(engine_db, row.run_after) <= 34
    assert _claim(engine_db, OTHER) is None


def test_fail_by_another_instance_changes_nothing(engine_db) -> None:
    _enqueue(engine_db)
    claimed = _claim(engine_db)

    assert not jobs.fail(engine_db, claimed.id, OTHER)

    row = _row(engine_db, claimed.id)
    assert (row.claimed_by, row.run_after) == (WORKER, None)


def test_snooze_waits_one_lease_and_gives_the_attempt_back(engine_db) -> None:
    _enqueue(engine_db)
    claimed = _claim(engine_db)

    assert jobs.snooze(engine_db, claimed.id, WORKER)

    row = _row(engine_db, claimed.id)
    assert (row.claimed_by, row.attempts) == (None, 0)
    lease = LEASE.total_seconds()
    assert lease - 5 < _in(engine_db, row.run_after) <= lease
    assert _claim(engine_db, OTHER) is None


def test_enqueue_of_an_open_unclaimed_job_wakes_it_instead_of_inserting(
    engine_db,
) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    jobs.fail(engine_db, job.id, WORKER)
    assert _in(engine_db, _row(engine_db, job.id).run_after) > 20

    again = jobs.enqueue(engine_db, "run", job.ref_id, group_key=None, wake=True)
    engine_db.commit()

    assert again.id == job.id
    assert _in(engine_db, _row(engine_db, job.id).run_after) <= 0
    assert engine_db.scalar(select(func.count(Job.id))) == 1
    engine_db.rollback()
    assert _claim(engine_db, OTHER) is not None


def test_wake_of_a_claimed_open_job_is_kept_when_the_claim_steps_aside(
    engine_db,
) -> None:
    job = _enqueue(engine_db)
    claimed = _claim(engine_db)

    jobs.enqueue(engine_db, "run", job.ref_id, group_key=None, wake=True)
    engine_db.commit()
    assert _in(engine_db, _row(engine_db, job.id).run_after) <= 0

    assert jobs.snooze(engine_db, claimed.id, WORKER)
    assert _in(engine_db, _row(engine_db, job.id).run_after) <= 0
    assert _claim(engine_db, OTHER) is not None
    assert _row(engine_db, job.id).run_after is None
