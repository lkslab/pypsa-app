"""The hub's publishing site: request rows, the in-process store, one publish."""

from __future__ import annotations

import hashlib
import shutil
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Job,
    Run,
    StorePublishRequest,
)
from pypsa_app.backend.schemas.store import SnapshotFile, SnapshotPublish
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store import snapshots
from pypsa_app.backend.services.store.snapshots import current_files
from pypsa_app.backend.workdir.paths import project_dir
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
    yield from ((db, project, bkt) for bkt in moto_bucket(monkeypatch))


def _open_jobs(db: Session, project: Project) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(
            sa.select(Job).where(
                Job.kind == "publish",
                Job.ref_id == project.id,
                Job.done_at.is_(None),
            )
        )
    )


def test_a_request_marks_its_run_unpublished_and_opens_one_job(world) -> None:
    db, project, _ = world
    run = _queued_run(db, project, _backend(db))

    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    db.refresh(run)
    assert run.published is False
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 2
    (job,) = _open_jobs(db, project)
    assert job.group_key == f"project:{project.id}"


def test_two_requests_coalesce_into_one_version(world) -> None:
    db, project, _ = world
    run = _queued_run(db, project, _backend(db))
    put_file(project, "results/out.csv", b"a,b\n1,2\n")
    hub.request_publish(db, project.id, cause="write")
    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    db.commit()

    result = hub.publish_project(project.id)

    assert (result.version, result.written) == (1, True)
    snap = snapshots.read_snapshot(db, project.id, None)
    assert snap.cause == "run"
    assert snap.run_id == run.id
    assert "results/out.csv" in current_files(db, project.id)
    db.expire_all()
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 0
    assert db.get(Run, run.id).published is True


def _site_adds(bkt: Bucket, project: Project, name: str, data: bytes) -> None:
    """A site's commit of ``name`` on top of the current snapshot, as version 2."""
    digest = hashlib.sha256(data).hexdigest()
    bkt.put_bytes(f"objects/{digest}", data)
    with new_session() as other:
        files = [
            SnapshotFile(path=f.path, hash=f.hash, size=f.size)
            for f in current_files(other, project.id).values()
        ]
        files.append(SnapshotFile(path=name, hash=digest, size=len(data)))
        snapshots.publish_snapshot(
            other,
            bkt,
            project.id,
            SnapshotPublish(version=2, cause="run", files=files),
        )


def test_a_publish_behind_current_merges_and_leaves_the_marker(world) -> None:
    db, project, bkt = world
    put_file(project, "a.txt", b"mine")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    hub.publish_project(project.id)
    _site_adds(bkt, project, "run.txt", b"theirs")
    put_file(project, "a.txt", b"mine, edited")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    result = hub.publish_project(project.id)

    assert (result.version, result.written, result.merged) == (3, True, True)
    files = current_files(db, project.id)
    assert sorted(files) == ["a.txt", "run.txt"]
    assert files["a.txt"].hash == hashlib.sha256(b"mine, edited").hexdigest()
    assert hub._marker_version(project_dir(project)) == 1


def test_a_publish_at_current_writes_the_marker(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"mine")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    result = hub.publish_project(project.id)

    assert (result.version, result.merged) == (1, False)
    assert hub._marker_version(project_dir(project)) == 1


def test_an_unchanged_tree_publishes_nothing(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"same")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    first = hub.publish_project(project.id)

    again = hub.publish_project(project.id, cause="backfill")

    assert (first.version, first.written) == (1, True)
    assert (again.version, again.written) == (1, False)


def test_a_missing_workdir_consumes_its_requests(world) -> None:
    db, project, _ = world
    shutil.rmtree(project_dir(project))
    run = _queued_run(db, project, _backend(db))
    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    db.commit()

    result = hub.publish_project(project.id)

    assert result.written is False
    db.expire_all()
    assert db.get(Run, run.id).published is True
