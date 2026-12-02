"""The `fill` job: a fills row run through the fetch engine over the fake backend."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import os
import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import FileFill, Run, RunStatus, StorePublishRequest
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects import fill as fill_service
from pypsa_app.backend.services.projects.fill import (
    fetch_entries,
    open_fills,
    run_fill,
    start_fill,
)
from pypsa_app.backend.workdir.manifest import read_manifest, store_links
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.worker.jobs.fill import entry
from runner.contentstore import Fill
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.study import add_backend

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def world(store_env) -> tuple[Session, Project, FakeComputeBackend]:
    db, _user, project = store_env
    add_backend(db, "slurm", local=False)
    fake = install_fake_backend(
        FakeComputeBackend(shares_storage=False, remote_files={})
    )
    return db, project, fake


async def start(
    db: Session, project: Project, fake: FakeComputeBackend, data: dict[str, bytes]
) -> FileFill:
    fake.remote_files.update(data)
    await files.refresh(db, project, "slurm")
    manifest = read_manifest(project_dir(project))
    entries = sorted(manifest.entries, key=lambda e: e.path)
    return start_fill(db, project, "slurm", entries)


def row(fill: FileFill) -> FileFill:
    with new_session() as db:
        got = db.get(FileFill, fill.id)
        assert got is not None
        db.expunge(got)
        return got


def test_start_fill_inserts_a_queued_row_and_a_claimable_job(world) -> None:
    db, project, fake = world
    fill = asyncio.run(start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"}))

    assert (fill.status, fill.bytes_done, fill.bytes_total) == ("queued", 0, 6)
    assert fill.paths == ["a.nc", "b.nc"]
    assert open_fills(db, project) == [fill]
    db.commit()
    claimed = claim_job(db, kinds=("fill",), claimed_by=uuid.uuid4())
    assert claimed is not None
    assert claimed.ref_id == fill.id


async def test_every_file_turns_present_before_the_fill_ends(world) -> None:
    db, project, fake = world
    fill = await start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})
    seen: list[bool] = []
    real = fake.fetch

    async def spy(workdir, requests, store, **kwargs):
        if requests[0].path == "b.nc":
            seen.append((project_dir(project) / "a.nc").exists())
        return await real(workdir, requests, store, **kwargs)

    fake.fetch = spy  # type: ignore[method-assign]

    await run_fill(fill.id)

    assert seen == [True]
    done = row(fill)
    assert (done.status, done.bytes_done, done.bytes_total) == ("done", 6, 6)
    assert (project_dir(project) / "b.nc").read_bytes() == b"bb"
    assert sorted(store_links(project_dir(project))) == ["a.nc", "b.nc"]
    assert open_fills(db, project) == []


async def test_a_finished_fill_requests_one_publish(world, monkeypatch) -> None:
    db, project, fake = world
    monkeypatch.setattr(
        "pypsa_app.backend.services.projects.publish.bucket", lambda: object()
    )
    fill = await start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})

    await run_fill(fill.id)

    with new_session() as other:
        causes = [r.cause for r in other.scalars(sa.select(StorePublishRequest))]
    assert causes == ["write"]


async def test_the_settle_thread_never_touches_the_tick_session(world) -> None:
    db, project, fake = world
    fill = await start(
        db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb", "c.nc": b"c"}
    )
    real = fill_service.settle_one
    attached: list[object] = []

    def spy(proj, *args, **kwargs):
        # A Session is not thread-safe: the project must not be bound to the
        # session the loop thread commits each tick.
        attached.append(sa.inspect(proj).session)
        return real(proj, *args, **kwargs)

    await run_fill(fill.id, tick_s=0.0, settle=spy)

    assert attached == [None] * 3
    assert row(fill).status == "done"


async def test_progress_counts_finished_files_plus_the_one_in_flight(world) -> None:
    db, project, fake = world
    fill = await start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})
    entries = read_manifest(project_dir(project)).entries
    seen: list[int] = []

    async def record(n: int) -> None:
        seen.append(n)

    states = await fetch_entries(
        project,
        fake,
        entries,
        content_store(),
        claim_wait=0,
        running_id=lambda: None,
        on_progress=record,
    )

    assert fake.fetched == [["a.nc"], ["b.nc"]]
    assert {p: s.state for p, s in states.items()} == {
        "a.nc": "fetched",
        "b.nc": "fetched",
    }
    assert seen == sorted(seen)
    assert seen[-1] == fill.bytes_total == 6
    assert any(4 < n < 6 for n in seen)


async def test_a_stop_during_a_busy_claim_ends_the_engine(world) -> None:
    db, project, fake = world
    await start(db, project, fake, {"a.nc": b"aa", "b.nc": b"bbbb"})
    entries = read_manifest(project_dir(project)).entries
    holder = content_store().begin(sha(b"aa"))
    assert isinstance(holder, Fill)
    try:

        async def stop() -> bool:
            return True

        states = await fetch_entries(
            project,
            fake,
            entries,
            content_store(),
            claim_wait=None,
            running_id=lambda: None,
            should_stop=stop,
        )
    finally:
        holder.close()

    assert "a.nc" not in states
    assert "b.nc" not in states
    assert fake.fetched == []


async def test_the_claim_is_held_while_the_file_settles(world) -> None:
    db, project, fake = world
    await start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})
    entries = read_manifest(project_dir(project)).entries
    real = fill_service.settle_one
    busy: list[bool] = []

    def spy(proj, store, entry, digest, **kwargs):
        # `begin` answers None once the object exists, so probe the claim's lock.
        marker = store.local_path(digest).with_suffix(".partial")
        fd = os.open(marker, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            busy.append(True)
        else:
            busy.append(False)
            marker.unlink()
        finally:
            os.close(fd)
        return real(proj, store, entry, digest, **kwargs)

    states = await fetch_entries(
        project,
        fake,
        entries,
        content_store(),
        claim_wait=0,
        running_id=lambda: None,
        settle=spy,
    )

    assert busy == [True, True]
    assert {p: s.state for p, s in states.items()} == {
        "a.nc": "fetched",
        "b.nc": "fetched",
    }


async def test_a_missing_row_ends_without_error(world) -> None:
    await run_fill(uuid.uuid4())


async def test_a_file_already_present_is_skipped_on_replan(world) -> None:
    db, project, fake = world
    fill = await start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})
    (project_dir(project) / "a.nc").write_bytes(b"aaaa")

    await run_fill(fill.id)

    assert fake.fetched == [["b.nc"]]
    assert row(fill).status == "done"


async def test_cancel_mid_fill_keeps_the_done_files_linked(world) -> None:
    db, project, fake = world
    fill = await start(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})
    claimed = claim_job(db, kinds=("fill",), claimed_by=uuid.uuid4())
    assert claimed is not None
    real = fake.fetch

    async def park_second(workdir, requests, store, **kwargs):
        if requests[0].path == "b.nc":
            with new_session() as other:
                jobs.request_cancel(other, "fill", fill.id)
                other.commit()
            await asyncio.Event().wait()
        return await real(workdir, requests, store, **kwargs)

    fake.fetch = park_second  # type: ignore[method-assign]

    await asyncio.wait_for(run_fill(fill.id), timeout=20)

    assert row(fill).status == "cancelled"
    assert (project_dir(project) / "a.nc").read_bytes() == b"aaaa"
    assert not (project_dir(project) / "b.nc").exists()


async def test_a_transport_error_fails_the_fill(world) -> None:
    db, project, fake = world
    fill = await start(db, project, fake, {"a.nc": b"aaaa"})

    async def boom(*_args, **_kwargs):
        msg = "link down"
        raise OSError(msg)

    fake.fetch = boom  # type: ignore[method-assign]

    await run_fill(fill.id)

    got = row(fill)
    assert got.status == "failed"
    assert got.error == "An unexpected error occurred"


async def test_a_mismatch_during_a_live_run_is_not_stored_or_linked(world) -> None:
    db, project, fake = world
    fill = await start(db, project, fake, {"m.nc": b"old"})
    fake.remote_files["m.nc"] = b"torn by a collect"
    db.add(
        Run(
            id=uuid.uuid4(),
            project_id=project.id,
            workflow="pypsa-eur",
            status=RunStatus.RUNNING,
        )
    )
    db.commit()

    await run_fill(fill.id)

    assert not content_store().has(sha(b"torn by a collect"))
    assert not (project_dir(project) / "m.nc").exists()
    [indexed] = read_manifest(project_dir(project)).entries
    assert indexed.hash == sha(b"old")
    assert store_links(project_dir(project)) == []


async def test_a_path_the_backend_omits_answers_missing_and_leaves_the_mirror(
    world,
) -> None:
    db, project, fake = world
    await start(db, project, fake, {"a.nc": b"aaaa"})
    fake.omitted.add("a.nc")
    entries = read_manifest(project_dir(project)).entries

    states = await fetch_entries(
        project,
        fake,
        entries,
        content_store(),
        claim_wait=0,
        running_id=lambda: None,
    )

    assert fake.fetched == [["a.nc"]]
    assert states["a.nc"].state == "missing"
    assert read_manifest(project_dir(project)).entries == []


async def test_a_mismatch_with_a_run_starting_mid_fetch_answers_live(world) -> None:
    db, project, fake = world
    await start(db, project, fake, {"m.nc": b"old"})
    fake.remote_files["m.nc"] = b"changed after indexing"
    entries = read_manifest(project_dir(project)).entries
    answers = iter([None, "run-1"])

    states = await fetch_entries(
        project,
        fake,
        entries,
        content_store(),
        claim_wait=0,
        running_id=lambda: next(answers),
    )

    assert states["m.nc"].state == "live"
    assert states["m.nc"].run_id == "run-1"
    assert store_links(project_dir(project)) == []
    assert not (project_dir(project) / "m.nc").exists()


async def test_an_unstored_outcome_answers_remote_and_links_nothing(world) -> None:
    db, project, fake = world
    await start(db, project, fake, {"a.nc": b"aaaa"})
    fake.unstored.add("a.nc")
    [indexed] = read_manifest(project_dir(project)).entries

    states = await fetch_entries(
        project,
        fake,
        [indexed],
        content_store(),
        claim_wait=0,
        running_id=lambda: None,
    )

    assert states["a.nc"].state == "remote"
    assert states["a.nc"].size == indexed.size
    assert states["a.nc"].source == indexed.source
    assert store_links(project_dir(project)) == []
    assert not (project_dir(project) / "a.nc").exists()


def test_the_entry_runs_the_fill_and_closes_the_job(world) -> None:
    db, project, fake = world
    fill = asyncio.run(start(db, project, fake, {"a.nc": b"aaaa"}))

    assert entry(fill.id) == 0

    assert row(fill).status == "done"
    db.expire_all()
    assert jobs.open_job(db, "fill", fill.id) is None
