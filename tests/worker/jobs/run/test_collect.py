"""Run job collect and pull, preparation, the project pin and `_drain` bytes."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    UnavailableError,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs.compute import CollectResult
from pypsa_app.backend.services.runs.status import (
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
)
from pypsa_app.backend.workdir.manifest import read_manifest
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import run as run_job
from runner.models import JobStatusResponse, TailResponse
from tests.support.callbacks import record_callbacks
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.git import mark_checkout

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from tests.worker.jobs.run.helpers import (
    _adopt,
    _backend,
    _execute,
    _make_clone_dir,
    _project,
    _queued_run,
    _row_at_collect,
    _running_run,
)

# --- collect / pull -----------------------------------------------------


async def test_finalize_calls_collect_once_with_the_runs_pull_patterns(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row, pull=["results/**", "logs/**"])
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    seen: list[dict[str, object]] = []
    fake.on_collect = lambda: _row_at_collect(run.id, seen)

    await _execute(run)

    assert fake.collected == [
        (str(run.id), str(project_dir(project)), ["results/**", "logs/**"])
    ]
    assert [s["status"] for s in seen] == [RunStatus.RUNNING]


async def test_collect_results_skipped_paths_land_on_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        collect_result=CollectResult(skipped_paths=["results/kept.nc"]),
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.skipped_paths == ["results/kept.nc"]


async def test_pull_error_on_a_row_settled_elsewhere_leaves_it_as_the_other_set_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row settled mid-flight keeps its status and reason even though `finalize` still
    pulls and the pull fails.
    """
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)

    class _SettlesMidFlight(FakeComputeBackend):
        async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
            with new_session() as other:
                row = other.get(Run, run.id)
                row.status = RunStatus.CANCELLED
                row.status_reason = "already settled"
                other.commit()
            return await super().status(job_id, workdir)

    fake = _SettlesMidFlight(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        collect_result=UnavailableError("backend unreachable"),
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "already settled"


async def test_pull_failure_after_a_clean_exit_settles_failed_with_the_pull_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        collect_result=UnavailableError("backend unreachable"),
    )
    install_fake_backend(fake)
    sender = record_callbacks()

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    assert [p.payload["status"] for p in sender.sent] == [RunStatus.FAILED.value]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 0
    assert row.status_reason == "pull failed: backend unreachable"


async def test_pull_failure_after_a_nonzero_exit_appends_to_the_exit_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=2)],
        collect_result=UnavailableError("backend unreachable"),
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2
    assert row.status_reason == (
        f"{REASON_NONZERO_EXIT.format(code=2)}; pull failed: backend unreachable"
    )


async def test_adoption_with_a_failing_pull_settles_failed_with_the_pull_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        collect_result=UnavailableError("backend unreachable"),
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "pull failed: backend unreachable"


# --- preparation ---------------------------------------------------------


async def test_missing_clone_fails_preparation_before_any_create_call(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.PreparationError):
        await _execute(run)

    assert fake.created == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_PREPARATION_FAILED


# --- the project pin -------------------------------------------------------


async def test_a_run_never_moves_the_project_pin(db: Session, tmp_path: Path) -> None:
    project = _project(db, workflow_sha="sha1")
    _make_clone_dir(project)
    backend_row = _backend(db)

    second = _queued_run(db, project, backend_row)
    fake2 = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="sha2")]
    )
    install_fake_backend(fake2)
    await _execute(second)
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha == "sha1"

    reg_dir = tmp_path / "registered"
    mark_checkout(reg_dir)
    reg_project = _project(db, path=str(reg_dir), workflow_sha="pinned")
    reg_run = _queued_run(db, reg_project, backend_row, workflow=str(reg_dir))
    fake3 = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="sha3")]
    )
    install_fake_backend(fake3)
    await _execute(reg_run)
    db.expire_all()
    assert db.get(Project, reg_project.id).workflow_sha == "pinned"


# --- _drain: byte-limit vs character-limit -----------------------------------


class _ByteMismatchTailBackend:
    """A `.tail`-only stub whose chunks are scripted by encoded byte length, so a
    full-limit chunk of multi-byte UTF-8 has fewer characters than `TAIL_LIMIT`.
    """

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self.calls = 0

    async def tail(
        self, job_id: str, workdir: str, stream: str, offset: int, limit: int = 65536
    ) -> TailResponse:
        text = self._chunks[self.calls]
        self.calls += 1
        consumed = len(text.encode("utf-8"))
        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + consumed,
            data=text,
            exited=False,
        )


async def test_drain_measures_consumed_bytes_not_characters() -> None:
    """A chunk that consumed exactly `TAIL_LIMIT` bytes must not read as a short final
    chunk, or a multi-chunk backlog loses its remainder.
    """
    # Each "é" is 2 UTF-8 bytes, so this is exactly TAIL_LIMIT bytes but only
    # half as many characters.
    first = "é" * (run_job.TAIL_LIMIT // 2)
    second = "tail-remainder"
    backend = _ByteMismatchTailBackend([first, second])
    spec = run_job.RunSpec(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        backend_id=uuid.uuid4(),
        backend_name="b",
        workdir=Path("/tmp/does-not-matter"),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        pull=None,
        keep=[],
    )

    text, offset = await run_job._drain(backend, spec, "console", 0)

    assert text == first + second
    assert backend.calls == 2
    assert offset == len(first.encode("utf-8")) + len(second.encode("utf-8"))


# --- the manifest at collect ---------------------------------------------


async def _finalize_with(
    db: Session, fake: FakeComputeBackend, outcome: run_job._Outcome
) -> tuple[Run, Path]:
    project = _project(db)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    spec = run_job._spec_from(run)
    await run_job.finalize(spec, fake, outcome)
    return run, project_dir(project)


@pytest.mark.parametrize(
    "outcome",
    [
        run_job._Outcome(RunStatus.COMPLETED, exit_code=0),
        run_job._Outcome(RunStatus.FAILED, exit_code=1),
        run_job._Outcome(RunStatus.CANCELLED),
    ],
    ids=["completed", "failed", "cancelled"],
)
async def test_finalize_writes_the_manifest_on_a_non_sharing_backend(
    db: Session, outcome: run_job._Outcome
) -> None:
    fake = FakeComputeBackend(shares_storage=False, remote_files={"out/a.nc": b"abc"})

    run, workdir = await _finalize_with(db, fake, outcome)

    manifest = read_manifest(workdir)
    row_backend = db.get(Run, run.id).backend.name
    assert list(manifest.sources) == [row_backend]
    assert manifest.sources[row_backend].run_id == str(run.id)
    assert {e.path: e.size for e in manifest.entries if e.kind == "file"} == {
        "out/a.nc": 3
    }


async def test_finalize_writes_no_manifest_on_a_sharing_backend(db: Session) -> None:
    fake = FakeComputeBackend(shares_storage=True, remote_files={"a": b"x"})

    _, workdir = await _finalize_with(
        db, fake, run_job._Outcome(RunStatus.COMPLETED, exit_code=0)
    )

    assert read_manifest(workdir).entries == []
    assert not (workdir / ".pypsa-app" / "files.json").exists()


async def test_finalize_writes_the_manifest_after_a_pull_failure(db: Session) -> None:
    fake = FakeComputeBackend(
        shares_storage=False,
        remote_files={"a": b"x"},
        collect_result=UnavailableError("down"),
    )

    run, workdir = await _finalize_with(
        db, fake, run_job._Outcome(RunStatus.COMPLETED, exit_code=0)
    )

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.FAILED
    assert [e.path for e in read_manifest(workdir).entries] == ["a"]


async def test_an_index_that_raises_still_settles_the_run(db: Session) -> None:
    class _Broken(FakeComputeBackend):
        async def index(self, workdir: str, *, hash_budget: float):  # type: ignore[override]
            msg = "boom"
            raise RuntimeError(msg)

    fake = _Broken(shares_storage=False)

    run, workdir = await _finalize_with(
        db, fake, run_job._Outcome(RunStatus.COMPLETED, exit_code=0)
    )

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert read_manifest(workdir).entries == []
