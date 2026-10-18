"""The jobs contract over the real engine: claim, groups, leases, cancel, prune."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.claims import claim_job, db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Job, Task, TaskStatus
from pypsa_app.backend.settings import JobKind

WORKER = uuid.uuid4()
OTHER = uuid.uuid4()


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
    _enqueue(engine_db, "task", age=500)
    newer = _enqueue(engine_db, age=10)
    oldest = _enqueue(engine_db, age=100)
    first = _claim(engine_db)
    assert first is not None
    assert first.id == oldest.id
    assert first.claimed_by == WORKER
    assert first.attempts == 1
    assert first.lease_until is not None
    assert first.heartbeat_at is not None
    second = _claim(engine_db)
    assert second is not None
    assert second.id == newer.id
    assert _claim(engine_db) is None
    assert _claim(engine_db, kinds=("task",)) is not None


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
    assert jobs.renew(engine_db, job.id, WORKER) is False
    jobs.request_cancel(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.renew(engine_db, job.id, WORKER) is True
    assert jobs.renew(engine_db, job.id, OTHER) is None
    _expire(engine_db, job.id)
    assert jobs.renew(engine_db, job.id, WORKER) is None
    assert _claim(engine_db, OTHER).id == job.id
    assert jobs.renew(engine_db, job.id, WORKER) is None
    jobs.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.renew(engine_db, job.id, OTHER) is None


def test_reclaim_reacquires_a_lapsed_lease_only_for_its_holder(engine_db) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    _expire(engine_db, job.id)
    assert jobs.renew(engine_db, job.id, WORKER) is None
    assert jobs.reclaim(engine_db, job.id, OTHER) is False
    assert jobs.reclaim(engine_db, job.id, WORKER) is True
    assert jobs.renew(engine_db, job.id, WORKER) is False
    assert _claim(engine_db, OTHER) is None
    _expire(engine_db, job.id)
    assert _claim(engine_db, OTHER).id == job.id
    assert jobs.reclaim(engine_db, job.id, WORKER) is False
    jobs.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert jobs.reclaim(engine_db, job.id, OTHER) is False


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


def test_one_open_row_per_kind_and_ref(engine_db) -> None:
    job = _enqueue(engine_db)
    jobs.enqueue(engine_db, "run", job.ref_id, group_key=None)
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()
    jobs.enqueue(engine_db, "task", job.ref_id, group_key=None)
    engine_db.commit()
    jobs.mark_done(engine_db, "run", job.ref_id)
    jobs.enqueue(engine_db, "run", job.ref_id, group_key=None)
    engine_db.commit()


def test_prune_drops_old_done_jobs_and_finished_tasks(engine_db) -> None:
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
    old_task = Task(kind="clone", status=TaskStatus.SUCCEEDED, label="a", payload={})
    fresh_task = Task(kind="clone", status=TaskStatus.SUCCEEDED, label="b", payload={})
    running_task = Task(kind="clone", status=TaskStatus.RUNNING, label="c", payload={})
    engine_db.add_all([old_task, fresh_task, running_task])
    engine_db.flush()
    engine_db.execute(
        update(Task)
        .where(Task.id == old_task.id)
        .values(finished_at=db_now(-timedelta(days=2)))
    )
    engine_db.execute(
        update(Task).where(Task.id == fresh_task.id).values(finished_at=db_now())
    )
    assert jobs.prune(engine_db) == 2
    engine_db.commit()
    assert set(engine_db.scalars(select(Job.id))) == {fresh_done.id, open_job.id}
    assert set(engine_db.scalars(select(Task.id))) == {fresh_task.id, running_task.id}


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


def test_claim_takes_all_four_kinds(engine_db) -> None:
    kinds: tuple[JobKind, ...] = ("run", "task", "turn", "cell_run")
    for kind in kinds:
        _enqueue(engine_db, kind)
    claimed = {_claim(engine_db, kinds=kinds).kind for _ in kinds}  # type: ignore[union-attr]
    assert claimed == set(kinds)
    assert _claim(engine_db, kinds=kinds) is None
