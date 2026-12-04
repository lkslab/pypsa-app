"""A bucket-backed cluster run: the site step proposes, the hub never collects."""

from __future__ import annotations

from typing import TYPE_CHECKING

import boto3
import pytest
import sqlalchemy as sa

from pypsa_app.backend.models import Job, Project, Run, RunStatus, StorePublishRequest
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store.snapshots import current_files
from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs import run as run_job
from runner.models import JobStatusResponse
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import NAME, moto_bucket
from tests.support.settings import settings_override
from tests.support.workdir import put_file
from tests.worker.jobs.run.helpers import _backend, _execute, _queued_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket

EXITED = JobStatusResponse(job_id="x", state="exited", exit_code=0)


@pytest.fixture
def local_world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    yield from ((db, project, b) for b in moto_bucket(monkeypatch))


@pytest.fixture
def world(local_world) -> tuple[Session, Project, Bucket]:
    settings_override(mode="server")
    return local_world


def _cluster(db: Session, project: Project, state: object = "none"):
    fake = install_fake_backend(FakeComputeBackend([EXITED], shares_storage=False))
    fake.proposal_state = state  # type: ignore[assignment]
    return fake, _queued_run(db, project, _backend(db), pull=["results/**"])


def _proposal_jobs(db: Session, run: Run) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(
            sa.select(Job).where(
                Job.kind == "proposal", Job.ref_id == run.id, Job.done_at.is_(None)
            )
        )
    )


async def test_store_mode_finalize_never_collects_or_indexes(
    world,
) -> None:
    db, project, _bkt = world
    fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    assert fake.collected == []
    assert fake.index_calls == 0
    assert [p[0] for p in fake.proposals] == [str(run.id)]
    assert fake.created[0][1].site_store is not None
    assert fake.created[0][1].site_store.project_id == str(project.id)
    assert fake.created[0][1].site_store.exclude == settings.store_exclude


async def test_a_delivered_proposal_settles_the_run(world) -> None:
    db, project, _bkt = world
    _fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert _proposal_jobs(db, run) == []
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 0
    assert not db.scalars(
        sa.select(Job).where(Job.kind == "publish", Job.done_at.is_(None))
    ).all()


async def test_a_pending_proposal_leaves_the_run_unpublished_with_a_job(world) -> None:
    db, project, _bkt = world
    _fake, run = _cluster(db, project, "pending")

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.published) == (RunStatus.COMPLETED, False)
    assert len(_proposal_jobs(db, run)) == 1


async def test_a_delivery_error_counts_as_pending(world) -> None:
    db, project, _bkt = world
    _fake, run = _cluster(db, project, RuntimeError("ssh down"))

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).published is False
    assert len(_proposal_jobs(db, run)) == 1


def test_pending_hub_requests_are_published_before_launch(world) -> None:
    db, project, _bkt = world
    put_file(project, "uploads/in.csv", b"1\n")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    fake, run = _cluster(db, project)
    published_at_create: list[bool] = []
    real_create = fake.create

    async def create(job_id, spec):
        published_at_create.append("uploads/in.csv" in current_files(db, project.id))
        return await real_create(job_id, spec)

    fake.create = create  # type: ignore[method-assign]

    run_job.entry(run.id)

    assert published_at_create == [True]
    db.expire_all()
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 0


async def test_a_failed_pre_launch_publish_fails_the_run(world) -> None:
    db, project, _bkt = world
    fake, run = _cluster(db, project)
    boto3.client("s3", region_name="us-east-1").delete_bucket(Bucket=NAME)

    run_job.entry(run.id)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == run_job.REASON_WORKDIR_UNAVAILABLE
    assert fake.created == []


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_without_a_bucket_collect_still_runs(local_world) -> None:
    db, project, _bkt = local_world
    fake, run = _cluster(db, project, "delivered")

    await _execute(run)

    assert len(fake.collected) == 1
    assert fake.proposals == []
    assert fake.created[0][1].site_store is None
