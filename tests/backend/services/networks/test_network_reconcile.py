"""The reconcile job does every network file write: each due kind on its own."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
import respx
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.models import (
    Job,
    NetworkSourceVerdict,
    Project,
    ProjectRole,
    RunStatus,
    SourceOrigin,
    User,
    VerdictKind,
)
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.networks import ingest
from pypsa_app.backend.services.networks import reconcile as reconcile_module
from pypsa_app.backend.services.networks import scan as scan_module
from pypsa_app.backend.services.networks.reconcile import (
    INTERRUPTED_DETAIL,
    MAX_CONVERSION_ATTEMPTS,
    reconcile,
)
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.services.networks.verdicts import read_verdicts, set_verdict
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import read_stamp
from pypsa_app.backend.workdir.uploads import (
    list_staged_uploads,
    partial_upload_path,
    stage_upload,
)
from pypsa_app.worker.jobs import reconcile as worker_reconcile
from pypsa_app.worker.jobs.reconcile import entry
from tests.support.git import mark_checkout
from tests.support.networks import (
    add_network,
    age_partial,
    age_verdict,
    cutout_stub_nc,
    stage_file,
    tiny,
    write_nc,
)
from tests.support.settings import settings_override
from tests.support.users import add_project
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture
def env(db: Session, monkeypatch: pytest.MonkeyPatch):
    # Records here are written a moment before the scan looks at them.
    monkeypatch.setattr(scan_module, "ORPHAN_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(reconcile_module, "validate_external_url", lambda _url: None)
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    root = project_dir(project)
    mark_checkout(root)
    return db, project, root


def verdicts(db: Session, project: Project) -> dict[str, NetworkSourceVerdict]:
    db.expire_all()
    return read_verdicts(db, project)


def stage_url(project: Project, url: str) -> str:
    upload_id, _path = stage_upload(project, url.rsplit("/", 1)[-1], url=url)
    return upload_id


def raising(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> list[int]:
    calls: list[int] = []

    def fail(*_args, **_kwargs):
        calls.append(1)
        raise exc

    monkeypatch.setattr(reconcile_module, "convert_to_record", fail)
    return calls


def test_an_unsniffed_cutout_gets_a_not_network_verdict(env) -> None:
    db, project, root = env
    cutout_stub_nc(root / "cutouts" / "europe.nc")

    reconcile(project)

    verdict = verdicts(db, project)["cutouts/europe.nc"]
    assert verdict.kind is VerdictKind.NOT_NETWORK
    assert scan(db, project, live=False).entries == []


def test_a_cutout_does_not_reserve_the_record_path(env) -> None:
    db, project, root = env
    cutout_stub_nc(root / "foo.nc")
    tiny().export_to_hdf5(root / "foo.h5")

    reconcile(project)

    assert (root / "foo.record").is_dir()
    assert [e.path for e in scan(db, project, live=False).entries] == ["foo.record"]


def test_a_network_source_converts_and_clears_its_verdict(env) -> None:
    db, project, root = env
    write_nc(root / "study.nc")

    reconcile(project)

    assert (root / "study.record").is_dir()
    assert "study.nc" not in verdicts(db, project)
    assert [e.state for e in scan(db, project, live=False).entries] == ["ready"]


def test_an_unprocessable_source_fails_for_good(env) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    source = root / "study.nc"

    def refuse(*_args, **_kwargs):
        msg = "voltage has two dtypes"
        raise UnprocessableError(msg)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reconcile_module, "convert_to_record", refuse)
        reconcile(project)

    verdict = verdicts(db, project)["study.nc"]
    assert (verdict.kind, verdict.transient) == (VerdictKind.FAILED, False)
    assert verdict.detail == "voltage has two dtypes"
    assert verdict.retry_at is None
    assert not (root / "study.record").exists()
    listed = scan(db, project, live=False)
    assert [(e.state, e.error) for e in listed.entries] == [
        ("failed", "voltage has two dtypes")
    ]
    assert listed.due_sources == []
    assert source.exists()


def test_a_disk_full_write_walks_the_ladder_and_sticks_failed(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    raising(monkeypatch, UnavailableError("disk full"))

    for expected in (1, 2):
        reconcile(project, retry_delays=(0.0, 0.0))
        verdict = verdicts(db, project)["study.nc"]
        assert (verdict.transient, verdict.attempts) == (True, expected)
        assert verdict.detail == "disk full; it will be retried"
        assert verdict.retry_at is not None
    reconcile(project, retry_delays=(0.0, 0.0))

    verdict = verdicts(db, project)["study.nc"]
    assert not verdict.transient
    assert verdict.attempts == MAX_CONVERSION_ATTEMPTS
    assert verdict.retry_at is None
    assert verdict.detail == "disk full"
    listed = scan(db, project, live=False)
    assert [e.state for e in listed.entries] == ["failed"]
    assert listed.due_sources == []


def test_an_early_retry_waits_for_its_time(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    calls = raising(monkeypatch, OSError("disk full"))

    reconcile(project)
    reconcile(project)

    assert len(calls) == 1
    verdict = verdicts(db, project)["study.nc"]
    assert verdict.detail == "the network file could not be read; it will be retried"
    monkeypatch.undo()
    age_verdict(db, project, "study.nc")
    monkeypatch.setattr(scan_module, "ORPHAN_GRACE_SECONDS", 0.0)
    reconcile(project)
    assert (root / "study.record").is_dir()
    assert "study.nc" not in verdicts(db, project)


def test_a_crash_mid_conversion_leaves_the_claimed_transient_row(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    raising(monkeypatch, RuntimeError("boom"))

    reconcile(project)

    verdict = verdicts(db, project)["study.nc"]
    assert verdict.transient
    assert verdict.attempts == 1
    assert verdict.detail == f"{INTERRUPTED_DETAIL}; it will be retried"
    assert verdict.retry_at is not None


def test_an_orphan_past_grace_is_dropped_and_its_verdict_pruned(env) -> None:
    db, project, root = env
    rel = add_network(project, rel="networks/gone.record")
    db.add(
        NetworkSourceVerdict(
            project_id=project.id,
            path="stale/source.nc",
            size=1,
            mtime_ns=1,
            kind=VerdictKind.NOT_NETWORK,
        )
    )
    db.commit()

    reconcile(project)

    assert not (root / rel).exists()
    assert verdicts(db, project) == {}


def test_an_orphan_stays_while_a_run_is_live_and_goes_under_run(env) -> None:
    db, project, root = env
    rel = add_network(project, rel="networks/gone.record")
    run = add_live_run(db, project, RunStatus.RUNNING)

    reconcile(project)
    assert (root / rel).is_dir()

    reconcile(project, run=run)
    assert not (root / rel).exists()


def test_a_quiet_reconcile_skips_the_live_check(env) -> None:
    db, project, root = env
    rel = add_network(project, rel="networks/gone.record")
    add_live_run(db, project, RunStatus.RUNNING)

    reconcile(project, quiet=True)

    assert not (root / rel).exists()


def test_a_staged_file_converts_beside_its_source_and_the_staging_goes(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert (root / "networks" / "grid.nc").is_file()
    assert read_stamp(root / "networks" / "grid.record").origin == "upload"
    assert list_staged_uploads(project) == []
    assert verdicts(db, project) == {}
    assert [
        (e.path, e.state, e.origin) for e in scan(db, project, live=False).entries
    ] == [("networks/grid.record", "ready", "upload")]


def test_a_staged_url_downloads_then_converts(env, tmp_path: Path) -> None:
    db, project, root = env
    body = write_nc(tmp_path / "grid.nc").read_bytes()
    stage_url(project, "https://example.com/data/grid.nc")

    with respx.mock as mock:
        mock.get("https://example.com/data/grid.nc").mock(
            return_value=httpx.Response(200, content=body)
        )
        reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert (root / "networks" / "grid.nc").read_bytes() == body
    assert list_staged_uploads(project) == []
    assert verdicts(db, project) == {}


@pytest.mark.parametrize(
    ("response", "limit_mb", "detail"),
    [
        (
            httpx.Response(302, headers={"location": "http://10.0.0.1/x"}),
            None,
            "URL returned a redirect. Provide a direct download link.",
        ),
        (
            httpx.Response(
                200, headers={"content-length": str(2 * 1024 * 1024)}, content=b"x"
            ),
            1,
            "Remote file too large. Maximum: 1 MB",
        ),
        (httpx.Response(404), None, "The remote server answered 404"),
    ],
    ids=["redirect", "oversize", "error-status"],
)
def test_a_refused_download_writes_its_detail_and_drops_the_staging(
    env, response, limit_mb, detail
) -> None:
    db, project, root = env
    if limit_mb is not None:
        settings_override(mode="server", max_upload_size_mb=limit_mb)
    stage_url(project, "https://example.com/grid.nc")

    with respx.mock as mock:
        mock.get("https://example.com/grid.nc").mock(return_value=response)
        reconcile(project)

    verdict = verdicts(db, project)["networks/grid.nc"]
    assert (verdict.kind, verdict.transient, verdict.origin) == (
        VerdictKind.FAILED,
        False,
        SourceOrigin.UPLOAD,
    )
    assert verdict.detail == detail
    assert list_staged_uploads(project) == []
    assert not (root / "networks" / "grid.record").exists()
    listed = scan(db, project, live=False).entries
    assert [(e.path, e.state, e.error, e.origin) for e in listed] == [
        ("networks/grid.nc", "failed", detail, "upload")
    ]


def test_a_second_staged_file_of_the_same_name_lands_at_the_next_free_name(
    env, tmp_path: Path
) -> None:
    _db, project, root = env
    source = write_nc(tmp_path / "grid.nc")
    stage_file(project, source)
    reconcile(project)
    stage_file(project, source)

    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert (root / "networks" / "grid-2.record").is_dir()
    assert (root / "networks" / "grid-2.nc").is_file()


def test_a_transient_upload_failure_keeps_the_staging_for_the_retry(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    with monkeypatch.context() as mp:
        raising(mp, UnavailableError("disk full"))
        reconcile(project, retry_delays=(0.0, 0.0))

    verdict = verdicts(db, project)["networks/grid.nc"]
    assert (verdict.transient, verdict.attempts) == (True, 1)
    assert len(list_staged_uploads(project)) == 1
    assert not (root / "networks" / "grid.nc").exists()

    reconcile(project, retry_delays=(0.0, 0.0))

    assert (root / "networks" / "grid.record").is_dir()
    assert list_staged_uploads(project) == []
    assert verdicts(db, project) == {}


def test_a_failed_publish_request_does_not_convert_the_upload_twice(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    def boom(*_a, **_k):
        raise OSError("db gone")

    monkeypatch.setattr(reconcile_module, "request_publish", boom)
    reconcile(project, quiet=True)

    assert list_staged_uploads(project) == []
    assert (root / "networks" / "grid.record").is_dir()


def test_a_staging_with_no_file_is_swept(env) -> None:
    _db, project, _root = env
    upload_id, path = stage_upload(project, "gone.nc")
    age_partial(path)

    reconcile(project)

    assert not path.parent.exists()
    assert upload_id


def test_a_download_still_receiving_is_not_claimed_again(env) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(
        project, "grid.nc", url="https://example.com/grid.nc"
    )
    partial_upload_path(path).write_bytes(b"half")
    (upload,) = list_staged_uploads(project)

    reconcile_module._reconcile_upload(project, upload, (0.0, 0.0))

    assert verdicts(db, project) == {}
    assert partial_upload_path(path).read_bytes() == b"half"
    assert [u.upload_id for u in list_staged_uploads(project)] == [upload_id]


def test_a_run_finalize_pass_leaves_staged_uploads_unclaimed(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    run = add_live_run(db, project, RunStatus.RUNNING)
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    reconcile(project, run=run)

    assert verdicts(db, project) == {}
    assert len(list_staged_uploads(project)) == 1

    run.status = RunStatus.COMPLETED
    db.commit()
    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()


def test_entry_rescans_for_an_upload_staged_during_the_pass(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    jobs.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()
    real = reconcile_module.reconcile

    def staging_midway(*args, **kwargs):
        seen = real(*args, **kwargs)
        # Not converted by this pass: it landed after the pass listed.
        stage_file(project, write_nc(tmp_path / "late.nc"))
        return seen

    monkeypatch.setattr(worker_reconcile, "reconcile", staging_midway)

    assert entry(project.id) == 0

    assert jobs.open_job(db, "reconcile", project.id) is not None


def test_entry_opens_no_follow_up_for_work_the_pass_saw(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, _root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))
    jobs.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()

    with monkeypatch.context() as mp:
        raising(mp, UnavailableError("disk full"))
        assert entry(project.id, retry_delays=(0.0, 0.0)) == 0

    assert jobs.open_job(db, "reconcile", project.id) is None


def test_a_run_stamps_the_records_of_sources_written_after_it_started(env) -> None:
    db, project, root = env
    run = add_live_run(db, project, RunStatus.RUNNING)
    run.started_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    write_nc(root / "old.nc")
    past = (datetime.now(UTC) - timedelta(hours=1)).timestamp()
    os.utime(root / "old.nc", (past, past))
    write_nc(root / "new.nc")

    reconcile(project, run=run)

    assert read_stamp(root / "old.record").run_id is None
    assert read_stamp(root / "new.record").run_id == str(run.id)


def test_entry_closes_the_job_and_reconciles(env) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    jobs.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()

    assert entry(project.id) == 0

    assert (root / "study.record").is_dir()
    assert jobs.open_job(db, "reconcile", project.id) is None


def test_entry_closes_the_job_of_a_missing_project(env) -> None:
    db, _project, _root = env
    ghost = uuid.uuid4()
    jobs.enqueue(db, "reconcile", ghost, group_key=None)
    db.commit()

    assert entry(ghost) == 0

    assert jobs.open_job(db, "reconcile", ghost) is None


def test_entry_gives_up_past_the_attempts_cap(
    env, caplog: pytest.LogCaptureFixture
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    job = jobs.enqueue(db, "reconcile", project.id, group_key=None)
    job.attempts = jobs.TASK_ATTEMPTS_CAP + 1
    db.commit()

    with caplog.at_level("WARNING"):
        assert entry(project.id) == 0

    assert (
        f"Reconcile gave up after {jobs.TASK_ATTEMPTS_CAP + 1} attempts" in caplog.text
    )
    assert not (root / "study.record").exists()
    db.expire_all()
    assert db.scalars(select(Job).where(Job.kind == "reconcile")).one().done_at


def test_deleting_a_failed_upload_clears_its_verdict(env) -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.services.networks.records import delete_network
    from tests.support.users import editor_access

    db, project, _root = env
    db.add(
        NetworkSourceVerdict(
            project_id=project.id,
            path="networks/grid.nc",
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            detail="bad",
            origin=SourceOrigin.UPLOAD,
        )
    )
    db.commit()
    access = editor_access(project)

    message = delete_network(access, "networks/grid.nc")

    assert message.message == "Network grid deleted successfully"
    assert verdicts(db, project) == {}
    with pytest.raises(NotFoundError):
        delete_network(access, "networks/grid.nc")


def test_a_chunked_oversize_download_fails_for_good_with_its_detail(env) -> None:
    db, project, root = env
    settings_override(mode="server", max_upload_size_mb=1)
    stage_url(project, "https://example.com/grid.nc")

    with respx.mock as mock:
        mock.get("https://example.com/grid.nc").mock(
            return_value=httpx.Response(200, content=iter([b"x" * (1024 * 1024)] * 2))
        )
        reconcile(project)

    verdict = verdicts(db, project)["networks/grid.nc"]
    assert (verdict.kind, verdict.transient) == (VerdictKind.FAILED, False)
    assert verdict.detail == "File too large. Maximum: 1 MB"
    assert list_staged_uploads(project) == []
    assert not (root / "networks" / "grid.record").exists()


def test_a_url_refused_at_download_time_fails_for_good(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _root = env

    def refuse(_url: str) -> None:
        msg = "URL resolves to a private address"
        raise ValueError(msg)

    monkeypatch.setattr(reconcile_module, "validate_external_url", refuse)
    stage_url(project, "https://example.com/grid.nc")

    reconcile(project)

    verdict = verdicts(db, project)["networks/grid.nc"]
    assert (verdict.kind, verdict.transient) == (VerdictKind.FAILED, False)
    assert verdict.detail == "URL resolves to a private address"
    assert list_staged_uploads(project) == []


def test_a_reupload_of_a_failed_name_is_tried_again(env, tmp_path: Path) -> None:
    db, project, root = env
    bad = tmp_path / "bad" / "grid.nc"
    bad.parent.mkdir()
    bad.write_bytes(b"not a network")
    stage_file(project, bad)
    reconcile(project)
    assert verdicts(db, project)["networks/grid.nc"].transient is False
    good = write_nc(tmp_path / "good" / "grid.nc")
    access = Access(
        db.scalar(select(User).where(User.username == "system")),
        project,
        role=ProjectRole.OWNER,
    )

    ingest.stage_upload_file(db, access, "grid.nc", [good.read_bytes()])
    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert verdicts(db, project) == {}


def test_an_upload_is_claimed_over_a_final_verdict_that_is_no_upload_failure(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    set_verdict(
        db,
        project,
        "networks/grid.nc",
        NetworkSourceVerdict(
            size=1, mtime_ns=1, kind=VerdictKind.NOT_NETWORK, detail="no"
        ),
    )
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()


def test_a_second_claimant_with_a_stale_scan_is_refused(env) -> None:
    db, project, root = env
    source = write_nc(root / "study.nc")
    stat = source.stat()
    stale_scan = scan(db, project, live=False)
    assert [s.path for s in stale_scan.due_sources] == ["study.nc"]

    first = reconcile_module._claim(
        project,
        "study.nc",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        origin=SourceOrigin.CONVERTED,
        by_stat=True,
        retry_delays=reconcile_module.CONVERSION_RETRY_DELAYS,
    )
    second = reconcile_module._claim(
        project,
        "study.nc",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        origin=SourceOrigin.CONVERTED,
        by_stat=True,
        retry_delays=reconcile_module.CONVERSION_RETRY_DELAYS,
    )

    assert first is not None
    assert second is None
    assert verdicts(db, project)["study.nc"].attempts == 1
