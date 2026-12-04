"""The `proposal` job: a run's undelivered proposal, retried until it lands."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.jobs import Outcome
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import proposal as job
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import moto_bucket
from tests.support.workdir import put_file
from tests.worker.jobs.run.helpers import _backend, _queued_run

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


def _unpublished(db: Session, project: Project, state: object):
    fake = install_fake_backend(FakeComputeBackend(shares_storage=False))
    fake.proposal_state = state  # type: ignore[assignment]
    run = _queued_run(db, project, _backend(db))
    run.published = False
    db.commit()
    return fake, run


def test_the_job_settles_once_the_backend_reports_delivered(
    world,
) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending")

    assert job.entry(run.id) == Outcome.FAILED

    fake.proposal_state = "delivered"
    assert job.entry(run.id) == Outcome.SETTLED
    assert [p[0] for p in fake.proposals] == [str(run.id)] * 2


def test_an_error_fails_the_job_for_the_workers_backoff(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, RuntimeError("ssh down"))

    assert job.entry(run.id) == Outcome.FAILED


def test_none_clears_the_flag(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, "none")

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).published is None


def test_a_published_run_is_settled_without_delivery(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "delivered")
    run.published = True
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert fake.proposals == []


def test_settle_run_version_brings_the_workdir_to_the_new_version(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.publish_project(project.id)
    put_file(project, "results/out.csv", b"1\n")
    hub.publish_project(project.id)
    workdir = project_dir(project)
    (workdir / "results/out.csv").unlink()
    hub._write_marker(workdir, 1)
    run = _queued_run(db, project, _backend(db))

    hub.settle_run_version(run.id)

    assert (workdir / "results/out.csv").read_bytes() == b"1\n"
    assert hub._marker_version(workdir) == 2
