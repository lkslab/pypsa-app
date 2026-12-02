"""The `publish` job: a run's end, an outage, coalescing and a mid-publish request."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import NotFoundError, PublishPendingError
from pypsa_app.backend.jobs import Outcome, claim_job, fail, snooze
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import (
    Job,
    ProjectRole,
    Run,
    RunStatus,
    StorePublishRequest,
    User,
)
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    _insert_run,
    resolve_run_target,
)
from pypsa_app.backend.services.store.snapshots import current_files, read_snapshot
from pypsa_app.worker.jobs import publish as job
from runner.models import JobStatusResponse
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import moto_bucket
from tests.support.users import editor_access
from tests.support.workdir import put_file
from tests.worker.jobs.run.helpers import _backend, _execute, _queued_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket
    from pypsa_app.backend.models import Project


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    yield from ((db, project, b) for b in moto_bucket(monkeypatch))


def _job(db: Session, project: Project) -> Job:
    db.expire_all()
    return db.scalars(
        sa.select(Job).where(Job.kind == "publish", Job.ref_id == project.id)
    ).one()


def _run_ends(db: Session, project: Project) -> Run:
    run = _queued_run(db, project, _backend(db))
    install_fake_backend(
        FakeComputeBackend([JobStatusResponse(job_id="x", state="exited", exit_code=0)])
    )
    return run


async def test_a_runs_end_leaves_a_snapshot_with_its_outputs(world) -> None:
    db, project, _bkt = world
    put_file(project, "results/out.csv", b"1,2\n")
    run = _run_ends(db, project)

    await _execute(run)
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert db.get(Run, run.id).published is False
    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).published is True
    assert read_snapshot(db, project.id, None).run_id == run.id
    assert "results/out.csv" in current_files(db, project.id)
    assert _job(db, project).done_at is not None


def _outage(monkeypatch: pytest.MonkeyPatch, bkt: Bucket) -> dict[str, bool]:
    """Make the bucket raise while `state["down"]` is set."""
    state = {"down": True}
    cls = type(bkt)
    for name in ("head", "head_blob", "presign_put", "put_bytes"):
        real = getattr(cls, name)

        def wrapped(self, *args, _real=real, **kwargs):
            if state["down"]:
                msg = "the bucket is down"
                raise BucketUnavailableError(msg)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, wrapped)
    return state


async def test_an_unreachable_bucket_keeps_the_run_and_blocks_the_next_until_it_lands(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, bkt = world
    put_file(project, "results/out.csv", b"1,2\n")
    run = _run_ends(db, project)
    state = _outage(monkeypatch, bkt)
    await _execute(run)
    db.rollback()
    assert (
        claim_job(db, kinds=("publish",), claimed_by=current_instance_id()) is not None
    )

    assert job.entry(project.id) == Outcome.FAILED

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.published) == (RunStatus.COMPLETED, False)
    assert _job(db, project).done_at is None
    with pytest.raises(PublishPendingError) as err:
        resolve_run_target(
            db,
            access=Access(user=_user(db), project=project, role=ProjectRole.OWNER),
        )
    assert err.value.extras() == {"run_id": str(run.id)}

    state["down"] = False
    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).published is True
    assert "results/out.csv" in current_files(db, project.id)
    assert _job(db, project).done_at is not None


def test_the_insert_refuses_an_unpublished_run_under_the_project_lock(world) -> None:
    db, project, _bkt = world
    backend = _backend(db)
    earlier = _queued_run(db, project, backend)
    earlier.published = False
    db.commit()

    with pytest.raises(PublishPendingError) as err:
        _insert_run(
            db,
            user=_user(db),
            project=project,
            backend=backend,
            params=RunCreateParams(workflow="w"),
            config_snapshot=None,
            keep=[],
        )

    assert err.value.extras() == {"run_id": str(earlier.id)}
    assert db.scalar(sa.select(sa.func.count(Run.id))) == 1


def _publish_claim(db: Session):
    db.rollback()
    return claim_job(db, kinds=("publish",), claimed_by=current_instance_id())


def test_a_live_run_snoozes_the_job_and_lets_the_queued_run_be_claimed(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    run = _queued_run(db, project, _backend(db))
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert _publish_claim(db) is not None

    assert job.entry(project.id) == Outcome.SNOOZE
    db.rollback()
    assert snooze(db, _job(db, project).id, current_instance_id())

    row = _job(db, project)
    assert (row.done_at, row.claimed_by, row.attempts) == (None, None, 0)
    assert _open_requests(db) == 1
    assert read_or_none(db, project) is None
    db.rollback()
    got = claim_job(db, kinds=("run",), claimed_by=uuid.uuid4())
    assert got is not None
    assert got.ref_id == run.id


def test_a_cancelled_queued_run_does_not_strand_the_pending_request(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    run = _queued_run(db, project, _backend(db))
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert _publish_claim(db) is not None
    assert job.entry(project.id) == Outcome.SNOOZE
    db.rollback()
    assert snooze(db, _job(db, project).id, current_instance_id())

    outcome = control.cancel_run(db, editor_access(project), db.get(Run, run.id))
    assert outcome is not None
    db.execute(
        sa.update(Job)
        .where(Job.kind == "publish")
        .values(run_after=db_now(timedelta(seconds=-1)))
    )
    db.commit()

    assert _publish_claim(db) is not None
    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    assert _open_requests(db) == 0
    assert read_snapshot(db, project.id, None).version == 1
    assert _job(db, project).done_at is not None


def test_a_failed_attempt_is_not_claimable_until_its_backoff_has_passed(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, bkt = world
    put_file(project, "a.txt", b"a")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    state = _outage(monkeypatch, bkt)
    assert _publish_claim(db) is not None

    assert job.entry(project.id) == Outcome.FAILED
    db.rollback()
    assert fail(db, _job(db, project).id, current_instance_id())

    row = _job(db, project)
    assert row.claimed_by is None
    delay = (row.run_after - db.scalar(sa.select(db_now()))).total_seconds()
    assert 25 < delay <= 34
    db.rollback()
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is None
    other = _backend(db)
    run = _queued_run(db, project, other)
    db.rollback()
    got = claim_job(db, kinds=("run",), claimed_by=uuid.uuid4())
    assert got is not None
    assert got.ref_id == run.id
    db.execute(sa.delete(Job).where(Job.kind == "run"))
    db.commit()
    state["down"] = False
    db.execute(
        sa.update(Job)
        .where(Job.kind == "publish")
        .values(run_after=db_now(timedelta(seconds=-30)))
    )
    db.commit()
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is not None


def test_a_second_loop_publishes_a_request_that_arrives_mid_publish(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    real = hub.publish
    calls: list[int] = []

    def with_arrival(*args, **kwargs):
        calls.append(1)
        got = real(*args, **kwargs)
        if len(calls) == 1:
            put_file(project, "b.txt", b"b")
            with new_session() as other:
                hub.request_publish(other, project.id, cause="upload")
                other.commit()
        return got

    monkeypatch.setattr(hub, "publish", with_arrival)

    assert job.entry(project.id) == Outcome.SETTLED

    db.expire_all()
    snap = read_snapshot(db, project.id, None)
    assert (len(calls), snap.version, snap.cause) == (2, 2, "upload")
    assert sorted(f.path for f in snap.files) == ["a.txt", "b.txt"]
    assert _job(db, project).done_at is not None
    assert _open_requests(db) == 0


def test_a_request_after_the_job_closed_opens_a_new_one(world) -> None:
    db, project, _bkt = world
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    job.entry(project.id)

    hub.request_publish(db, project.id, cause="write")
    db.commit()

    db.expire_all()
    open_jobs = db.scalars(
        sa.select(Job).where(Job.kind == "publish", Job.done_at.is_(None))
    ).all()
    assert len(open_jobs) == 1
    db.rollback()
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is not None


def _open_requests(db: Session) -> int:
    return db.scalar(sa.select(sa.func.count(StorePublishRequest.id)))


def read_or_none(db: Session, project: Project):
    try:
        return read_snapshot(db, project.id, None)
    except NotFoundError:
        return None


def _user(db: Session) -> User:
    return db.scalars(sa.select(User)).one()


def test_a_request_wakes_a_job_waiting_out_its_backoff(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert _publish_claim(db) is not None
    db.rollback()
    assert fail(db, _job(db, project).id, current_instance_id())
    assert claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4()) is None

    hub.request_publish(db, project.id, cause="write")
    db.commit()

    got = claim_job(db, kinds=("publish",), claimed_by=uuid.uuid4())
    assert got is not None
    assert got.attempts == 2
