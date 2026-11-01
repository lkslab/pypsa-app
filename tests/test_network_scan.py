"""The network scan reads a workdir into listing entries and writes nothing."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.models import (
    Job,
    NetworkSourceVerdict,
    RunStatus,
    SourceOrigin,
    User,
    VerdictKind,
)
from pypsa_app.backend.services.networks import scan as scan_module
from pypsa_app.backend.services.networks.scan import (
    enqueue_reconcile,
    list_networks,
    ready_networks,
    scan,
)
from pypsa_app.backend.services.networks.verdicts import set_verdict
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.uploads import (
    finish_staged_upload,
    partial_upload_path,
    stage_upload,
)
from tests.helpers.git import mark_checkout
from tests.helpers.networks import (
    add_network,
    age_partial,
    age_verdict,
    cutout_stub_nc,
    staged,
    tiny,
    write_nc,
)
from tests.helpers.users import add_project
from tests.helpers.workdir import add_live_run

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def env(app_factory, monkeypatch: pytest.MonkeyPatch) -> tuple[Session, Project, Path]:
    app_factory()
    # Records here are written a moment before the scan looks at them.
    monkeypatch.setattr(scan_module, "ORPHAN_GRACE_SECONDS", 0.0)
    with new_session() as db:
        system = db.scalar(select(User).where(User.username == "system"))
        project = add_project(db, system)
        root = project_dir(project)
        mark_checkout(root)
        yield db, project, root


def snapshot(db: Session, project: Project, root: Path) -> tuple[dict, list]:
    files = {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    db.expire_all()
    rows = sorted(
        (
            row.path,
            row.size,
            row.mtime_ns,
            row.kind,
            row.detail,
            row.transient,
            row.attempts,
            row.retry_at,
            row.origin,
        )
        for row in db.scalars(
            select(NetworkSourceVerdict).where(
                NetworkSourceVerdict.project_id == project.id
            )
        )
    )
    return files, rows


def open_reconcile_jobs(db: Session, project: Project) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == "reconcile",
                Job.ref_id == project.id,
                Job.done_at.is_(None),
            )
        )
    )


def seed_every_kind_of_work(db: Session, project: Project, root: Path) -> None:
    write_nc(root / "unsniffed.nc")
    failed = write_nc(root / "failed.nc")
    stat = failed.stat()
    set_verdict(
        db,
        project,
        "failed.nc",
        NetworkSourceVerdict(
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            kind=VerdictKind.FAILED,
            detail="disk full; it will be retried",
            transient=True,
            attempts=1,
            retry_at=db_now(timedelta(seconds=-5)),
        ),
    )
    add_network(project, rel="networks/orphan.record")
    staged(project, "up.nc")
    staged(project, "remote.nc", url="https://example.com/remote.nc")


def test_a_scan_writes_nothing_and_listing_opens_one_reconcile_job(env) -> None:
    db, project, root = env
    seed_every_kind_of_work(db, project, root)
    before = snapshot(db, project, root)

    listing = scan(db, project, live=False)

    assert [s.path for s in listing.due_sources] == ["failed.nc", "unsniffed.nc"]
    assert listing.orphans == ["networks/orphan.record"]
    assert sorted(u.filename for u in listing.uploads) == ["remote.nc", "up.nc"]
    assert listing.due
    assert snapshot(db, project, root) == before
    assert open_reconcile_jobs(db, project) == []

    list_networks(db, project)
    assert len(open_reconcile_jobs(db, project)) == 1
    assert snapshot(db, project, root) == before

    list_networks(db, project)
    assert len(open_reconcile_jobs(db, project)) == 1
    assert len(db.scalars(select(Job)).all()) == 1


def test_enqueue_reconcile_reports_whether_it_opened_a_job(env) -> None:
    db, project, _root = env

    assert enqueue_reconcile(db, project.id) is True
    assert enqueue_reconcile(db, project.id) is False


def test_a_live_run_lists_the_same_entries_with_nothing_due(env) -> None:
    db, project, root = env
    seed_every_kind_of_work(db, project, root)
    idle = scan(db, project, live=False)
    add_live_run(db, project, RunStatus.RUNNING)

    live = scan(db, project, live=True)
    listed = list_networks(db, project)

    assert live.entries == idle.entries
    assert listed.data == idle.entries
    assert not live.due
    assert (live.due_sources, live.orphans, live.uploads, live.stale) == (
        [],
        [],
        [],
        [],
    )
    assert open_reconcile_jobs(db, project) == []


def test_a_staged_upload_lists_converting_in_the_networks_folder(env) -> None:
    db, project, _root = env
    staged(project, "grid.nc")

    entries = scan(db, project, live=False).entries

    assert [(e.path, e.state, e.name, e.origin) for e in entries] == [
        ("networks/grid.nc", "converting", "grid", "upload")
    ]


def test_an_upload_failure_verdict_lists_failed_at_its_path(env) -> None:
    db, project, _root = env
    set_verdict(
        db,
        project,
        "networks/grid.nc",
        NetworkSourceVerdict(
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            detail="the file is no network",
            origin=SourceOrigin.UPLOAD,
        ),
    )

    entries = scan(db, project, live=False).entries

    assert [(e.path, e.state, e.error, e.origin) for e in entries] == [
        ("networks/grid.nc", "failed", "the file is no network", "upload")
    ]


def test_a_staging_with_no_file_or_a_failed_verdict_is_stale(env) -> None:
    db, project, root = env
    empty = staged(project, "gone.nc")
    failed = staged(project, "bad.nc")
    set_verdict(
        db,
        project,
        "networks/bad.nc",
        NetworkSourceVerdict(
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            detail="bad",
            origin=SourceOrigin.UPLOAD,
        ),
    )
    for path in (p for p in root.rglob("gone.nc") if p.is_file()):
        path.unlink()

    listing = scan(db, project, live=False)

    assert sorted(listing.stale) == sorted([empty, failed])
    assert listing.uploads == []


def test_a_file_still_streaming_is_neither_due_nor_stale(env) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(project, "big.nc")
    partial_upload_path(path).write_bytes(b"half")

    mid = scan(db, project, live=False)

    assert mid.uploads == []
    assert mid.stale == []
    path_parent = path.parent
    assert path_parent.is_dir()
    finish_staged_upload(path)
    done = scan(db, project, live=False)
    assert [u.upload_id for u in done.uploads] == [upload_id]


def test_an_unsniffed_source_and_a_failed_one_before_retry_list_as_expected(
    env,
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    stat = (root / "study.nc").stat()
    set_verdict(
        db,
        project,
        "study.nc",
        NetworkSourceVerdict(
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            kind=VerdictKind.FAILED,
            detail="disk full; it will be retried",
            transient=True,
            attempts=1,
            retry_at=db_now(timedelta(seconds=300)),
        ),
    )

    early = scan(db, project, live=False)
    assert [e.state for e in early.entries] == ["converting"]
    assert early.due_sources == []

    age_verdict(db, project, "study.nc")
    due = scan(db, project, live=False)
    assert [s.path for s in due.due_sources] == ["study.nc"]


def test_a_permanent_failure_lists_failed_with_its_detail(env) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    stat = (root / "study.nc").stat()
    set_verdict(
        db,
        project,
        "study.nc",
        NetworkSourceVerdict(
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            kind=VerdictKind.FAILED,
            detail="unreadable",
        ),
    )

    listing = scan(db, project, live=False)

    assert [(e.state, e.error) for e in listing.entries] == [("failed", "unreadable")]
    assert listing.due_sources == []


def test_a_second_source_for_a_claimed_record_fails(env) -> None:
    db, project, root = env
    write_nc(root / "foo.nc")
    tiny().export_to_hdf5(root / "foo.h5")

    entries = {e.path: e for e in scan(db, project, live=False).entries}

    assert entries["foo.nc"].state == "converting"
    assert entries["foo.h5"].state == "failed"
    assert (
        entries["foo.h5"].error == "another network file already converts to foo.record"
    )


def test_a_not_network_verdict_hides_the_cutout_and_frees_the_record_path(env) -> None:
    db, project, root = env
    cutout_stub_nc(root / "foo.nc")
    stat = (root / "foo.nc").stat()
    set_verdict(
        db,
        project,
        "foo.nc",
        NetworkSourceVerdict(
            size=stat.st_size, mtime_ns=stat.st_mtime_ns, kind=VerdictKind.NOT_NETWORK
        ),
    )
    tiny().export_to_hdf5(root / "foo.h5")

    entries = {e.path: e for e in scan(db, project, live=False).entries}

    assert set(entries) == {"foo.h5"}
    assert entries["foo.h5"].state == "converting"


def test_a_stampless_workflow_record_is_ready_and_never_an_orphan(
    env, make_record
) -> None:
    db, project, root = env
    make_record(root / "networks" / "mine.record")

    listing = scan(db, project, live=False)

    assert listing.orphans == []
    assert not listing.due
    assert [(e.path, e.state, e.origin) for e in listing.entries] == [
        ("networks/mine.record", "ready", "workflow")
    ]
    assert [e.path for e in ready_networks(db, project)] == ["networks/mine.record"]


def test_a_partial_file_past_the_grace_makes_the_staging_stale(env) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(project, "abandoned.nc")
    age_partial(path)

    listing = scan(db, project, live=False)

    assert listing.stale == [upload_id]
    assert listing.uploads == []


def test_an_upload_finishing_during_the_scan_is_not_stale(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(project, "racing.nc")
    partial_upload_path(path).write_bytes(b"x")
    real = workdir_uploads.list_staging_ids

    def ids_then_finish(proj):
        ids = real(proj)
        finish_staged_upload(path)
        return ids

    monkeypatch.setattr(workdir_uploads, "list_staging_ids", ids_then_finish)

    listing = scan(db, project, live=False)

    assert listing.stale == []
    assert [u.upload_id for u in listing.uploads] == [upload_id]
