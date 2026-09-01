from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from snakedispatch.backends.base import (
    CONTROL_DIR,
    DirtyWorkdirError,
    KeyedPrepareResult,
)
from snakedispatch.backends.local import LocalBackend
from snakedispatch.config import LocalConfig
from snakedispatch.models import JobCreate, JobStatus
from snakedispatch.store import JobStore
from snakedispatch.tasks import (
    ExecuteJobParams,
    execute_job,
    try_cleanup_keyed_job,
)

_JOB_ARTIFACTS = (".run.sh", ".pid", ".exitcode", ".stdout.log", "snkmt.db")


def _write_job_artifacts(work_dir: Path) -> None:
    control = work_dir / CONTROL_DIR
    control.mkdir(parents=True, exist_ok=True)
    for name in _JOB_ARTIFACTS:
        (control / name).write_text("stale")


def _git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def origin_repo(tmp_path: Path) -> Path:
    """A local git repo acting as the remote, with main and feature branches."""
    repo = tmp_path / "origin"
    repo.mkdir()
    _git("init", "-b", "main", cwd=repo)
    (repo / "Snakefile").write_text("rule all: pass\n")
    _git("add", ".", cwd=repo)
    _git("commit", "-m", "initial", cwd=repo)
    _git("checkout", "-b", "feature", cwd=repo)
    (repo / "extra.txt").write_text("feature content\n")
    _git("add", ".", cwd=repo)
    _git("commit", "-m", "feature commit", cwd=repo)
    _git("checkout", "main", cwd=repo)
    return repo


@pytest.fixture
def local_config(tmp_path: Path) -> LocalConfig:
    return LocalConfig(
        scratch_dir=str(tmp_path / "scratch"),
        workdir_root=str(tmp_path / "workdirs"),
    )


@pytest.fixture
def backend(local_config: LocalConfig) -> LocalBackend:
    return LocalBackend(local_config)


class TestPrepareKeyed:
    async def test_first_job_clones_second_reuses(
        self, backend: LocalBackend, origin_repo: Path, tmp_path: Path
    ) -> None:
        result1 = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        work_dir = tmp_path / "workdirs" / "proj-1"
        assert result1.work_dir == str(work_dir)
        assert (work_dir / "Snakefile").exists()
        assert result1.git_sha == _git("rev-parse", "HEAD", cwd=origin_repo)
        assert result1.git_dirty is False

        marker = work_dir / "marker.txt"
        marker.write_text("survives")

        result2 = await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)
        assert result2.work_dir == result1.work_dir
        assert marker.read_text() == "survives"

    async def test_no_ref_on_dirty_tree_runs_and_reports_dirty(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result1 = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        (Path(result1.work_dir) / "untracked.txt").write_text("local edit")

        result2 = await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)
        assert result2.git_dirty is True
        assert result2.git_sha == _git("rev-parse", "HEAD", cwd=origin_repo)

    async def test_ref_on_dirty_tree_raises(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        (Path(result.work_dir) / "untracked.txt").write_text("local edit")

        with pytest.raises(
            DirtyWorkdirError,
            match="workdir has local changes; cannot check out 'feature'",
        ):
            await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), "feature")

    async def test_ref_on_clean_tree_fetches_and_checks_out(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        result = await backend.prepare_keyed(
            "job-2", "proj-1", str(origin_repo), "feature"
        )
        feature_sha = _git("rev-parse", "feature", cwd=origin_repo)
        assert result.git_sha == feature_sha
        assert result.git_ref == "feature"
        assert result.git_dirty is False
        assert (Path(result.work_dir) / "extra.txt").exists()

    async def test_origin_mismatch_errors(
        self, backend: LocalBackend, origin_repo: Path, tmp_path: Path
    ) -> None:
        await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        other = tmp_path / "other-origin"
        other.mkdir()
        _git("init", "-b", "main", cwd=other)

        with pytest.raises(RuntimeError, match="origin"):
            await backend.prepare_keyed("job-2", "proj-1", str(other), None)

    async def test_non_git_workdir_errors(
        self, backend: LocalBackend, origin_repo: Path, tmp_path: Path
    ) -> None:
        squatter = tmp_path / "workdirs" / "proj-1"
        squatter.mkdir(parents=True)
        (squatter / "leftover.txt").write_text("not a clone")

        with pytest.raises(
            RuntimeError, match="workdir 'proj-1' exists but is not a git repository"
        ):
            await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        assert (squatter / "leftover.txt").read_text() == "not a clone"

    async def test_empty_workdir_is_cloned_into(
        self, backend: LocalBackend, origin_repo: Path, tmp_path: Path
    ) -> None:
        (tmp_path / "workdirs" / "proj-1").mkdir(parents=True)

        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        assert (Path(result.work_dir) / "Snakefile").exists()

    async def test_control_dir_git_excluded_once(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result1 = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        exclude = Path(result1.work_dir) / ".git" / "info" / "exclude"
        assert exclude.read_text().splitlines().count(f"{CONTROL_DIR}/") == 1

        await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)
        assert exclude.read_text().splitlines().count(f"{CONTROL_DIR}/") == 1

    async def test_leftover_control_dir_content_not_dirty(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        control = Path(result.work_dir) / CONTROL_DIR
        control.mkdir(parents=True, exist_ok=True)
        (control / "leftover.log").write_text("not a known control file")

        result2 = await backend.prepare_keyed(
            "job-2", "proj-1", str(origin_repo), "feature"
        )
        assert result2.git_dirty is False
        assert result2.git_sha == _git("rev-parse", "feature", cwd=origin_repo)

    async def test_shared_dir_symlinked_into_clone(
        self, origin_repo: Path, tmp_path: Path
    ) -> None:
        shared = tmp_path / "shared" / "cutouts"
        shared.mkdir(parents=True)
        (shared / "cutout.nc").write_text("data")
        config = LocalConfig(
            scratch_dir=str(tmp_path / "scratch"),
            workdir_root=str(tmp_path / "workdirs"),
            shared_dirs=[str(shared)],
        )
        backend = LocalBackend(config)

        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        link = Path(result.work_dir) / "cutouts"
        assert link.is_symlink()
        assert (link / "cutout.nc").read_text() == "data"

    async def test_shared_dir_does_not_clobber_existing_entry(
        self, origin_repo: Path, tmp_path: Path
    ) -> None:
        shared = tmp_path / "shared" / "data"
        shared.mkdir(parents=True)
        config = LocalConfig(
            scratch_dir=str(tmp_path / "scratch"),
            workdir_root=str(tmp_path / "workdirs"),
            shared_dirs=[str(shared)],
        )
        backend = LocalBackend(config)
        result1 = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        link = Path(result1.work_dir) / "data"
        link.unlink()
        link.mkdir()
        (link / "own.txt").write_text("mine")

        await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)

        assert not link.is_symlink()
        assert (link / "own.txt").read_text() == "mine"

    async def test_ref_run_after_completed_job_succeeds(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        _write_job_artifacts(Path(result.work_dir))

        result2 = await backend.prepare_keyed(
            "job-2", "proj-1", str(origin_repo), "feature"
        )
        assert result2.git_sha == _git("rev-parse", "feature", cwd=origin_repo)
        assert result2.git_dirty is False

    async def test_stale_control_files_removed_and_not_dirty(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        _write_job_artifacts(Path(result.work_dir))

        result2 = await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)
        assert result2.git_dirty is False
        for name in _JOB_ARTIFACTS:
            assert not (Path(result2.work_dir) / CONTROL_DIR / name).exists()

    async def test_user_change_still_dirty_alongside_control_files(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        work_dir = Path(result.work_dir)
        _write_job_artifacts(work_dir)
        (work_dir / "Snakefile").write_text("rule all: shell('changed')\n")

        result2 = await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)
        assert result2.git_dirty is True

    async def test_shared_dir_symlink_not_counted_dirty(
        self, origin_repo: Path, tmp_path: Path
    ) -> None:
        shared = tmp_path / "shared" / "cutouts"
        shared.mkdir(parents=True)
        config = LocalConfig(
            scratch_dir=str(tmp_path / "scratch"),
            workdir_root=str(tmp_path / "workdirs"),
            shared_dirs=[str(shared)],
        )
        backend = LocalBackend(config)
        await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        result2 = await backend.prepare_keyed("job-2", "proj-1", str(origin_repo), None)
        assert result2.git_dirty is False

        result3 = await backend.prepare_keyed(
            "job-3", "proj-1", str(origin_repo), "feature"
        )
        assert result3.git_dirty is False

    async def test_relative_shared_dir_resolves_to_absolute(
        self, origin_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shared = tmp_path / "shared" / "cutouts"
        shared.mkdir(parents=True)
        (shared / "cutout.nc").write_text("data")
        monkeypatch.chdir(tmp_path)
        config = LocalConfig(
            scratch_dir=str(tmp_path / "scratch"),
            workdir_root=str(tmp_path / "workdirs"),
            shared_dirs=["shared/cutouts"],
        )
        backend = LocalBackend(config)

        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)

        link = Path(result.work_dir) / "cutouts"
        assert link.is_symlink()
        assert link.readlink().is_absolute()
        assert (link / "cutout.nc").read_text() == "data"

    async def test_missing_workdir_root_errors(
        self, origin_repo: Path, tmp_path: Path
    ) -> None:
        config = LocalConfig(scratch_dir=str(tmp_path / "scratch"))
        backend = LocalBackend(config)
        with pytest.raises(RuntimeError, match="workdir_root"):
            await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)


class TestKeyedExecuteJob:
    async def test_dirty_tree_with_ref_marks_job_error(
        self, backend: LocalBackend, origin_repo: Path, tmp_path: Path
    ) -> None:
        result = await backend.prepare_keyed("seed", "proj-1", str(origin_repo), None)
        (Path(result.work_dir) / "untracked.txt").write_text("local edit")

        store = JobStore(data_dir=tmp_path / "data")
        store.create_job("keyed-1", workflow=str(origin_repo), workdir_key="proj-1")

        with pytest.raises(DirtyWorkdirError):
            await execute_job(
                store,
                backend,
                "keyed-1",
                workflow=str(origin_repo),
                params=ExecuteJobParams(workdir_key="proj-1", git_ref="feature"),
            )

        record = store.get_job("keyed-1")
        assert record.status == JobStatus.ERROR
        assert record.error == "workdir has local changes; cannot check out 'feature'"

    async def test_records_observed_git_state(
        self, backend: LocalBackend, origin_repo: Path, tmp_path: Path
    ) -> None:
        seed = await backend.prepare_keyed("seed", "proj-1", str(origin_repo), None)
        (Path(seed.work_dir) / "untracked.txt").write_text("local edit")

        fake_pixi = tmp_path / "bin" / "fake_pixi"
        fake_pixi.parent.mkdir(parents=True)
        fake_pixi.write_text("#!/bin/bash\nexit 0\n")
        fake_pixi.chmod(0o755)
        config = LocalConfig(
            scratch_dir=str(tmp_path / "scratch"),
            workdir_root=str(tmp_path / "workdirs"),
            pixi_path=str(fake_pixi),
        )
        backend = LocalBackend(config)

        store = JobStore(data_dir=tmp_path / "data")
        store.create_job("keyed-2", workflow=str(origin_repo), workdir_key="proj-1")

        await execute_job(
            store,
            backend,
            "keyed-2",
            workflow=str(origin_repo),
            params=ExecuteJobParams(workdir_key="proj-1"),
        )

        record = store.get_job("keyed-2")
        assert record.status == JobStatus.COMPLETED
        assert record.git_dirty is True
        assert record.git_sha == _git("rev-parse", "HEAD", cwd=origin_repo)
        assert record.work_dir == seed.work_dir


class TestKeyedCleanup:
    async def test_cleanup_keeps_directory_and_non_control_files(
        self, backend: LocalBackend, origin_repo: Path
    ) -> None:
        result = await backend.prepare_keyed("job-1", "proj-1", str(origin_repo), None)
        work_dir = Path(result.work_dir)
        control = work_dir / CONTROL_DIR
        control.mkdir(parents=True, exist_ok=True)
        (work_dir / "results.csv").write_text("a,b\n")
        (control / ".pid").write_text("999999999")
        (control / ".exitcode").write_text("0")

        await try_cleanup_keyed_job(
            backend, "job-1", str(work_dir), "proj-1", {}, kill=True
        )

        assert work_dir.exists()
        assert (work_dir / "Snakefile").exists()
        assert (work_dir / "results.csv").read_text() == "a,b\n"
        assert not (control / ".pid").exists()
        assert not (control / ".exitcode").exists()


def _keyed_prepare_stub() -> AsyncMock:
    async def fake_prepare_keyed(
        job_id: str,
        workdir_key: str | None,
        workflow: str,
        git_ref: str | None,
        *,
        workdir_path: str | None = None,
    ) -> KeyedPrepareResult:
        return KeyedPrepareResult(
            work_dir=f"/workdirs/{workdir_key}",
            git_ref=None,
            git_sha="abc123",
            git_dirty=False,
        )

    return AsyncMock(side_effect=fake_prepare_keyed)


class TestWorkdirKeyFifo:
    async def test_same_key_serializes_fifo(
        self, async_client, store, mock_backend
    ) -> None:
        mock_backend.accepts_workdir_key = True
        first_running = asyncio.Event()
        release_first = asyncio.Event()
        prepare_order: list[str] = []

        prepare_stub = _keyed_prepare_stub()

        async def fake_prepare_keyed(
            job_id: str,
            workdir_key: str | None,
            workflow: str,
            git_ref: str | None,
            *,
            workdir_path: str | None = None,
        ) -> KeyedPrepareResult:
            prepare_order.append(job_id)
            return await prepare_stub(job_id, workdir_key, workflow, git_ref)

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            if job_id == prepare_order[0]:
                first_running.set()
                await asyncio.wait_for(release_first.wait(), timeout=5)
            return 0

        mock_backend.prepare_keyed = AsyncMock(side_effect=fake_prepare_keyed)
        mock_backend.monitor = AsyncMock(side_effect=fake_monitor)
        mock_backend.list_workflow_files = AsyncMock(return_value=[])

        body = {"workflow": "https://github.com/org/repo.git", "workdir_key": "proj-1"}
        resp1 = await async_client.post("/jobs", json=body)
        resp2 = await async_client.post("/jobs", json=body)
        assert resp1.status_code == 201
        assert resp2.status_code == 201
        job1 = resp1.json()["job_id"]
        job2 = resp2.json()["job_id"]

        await asyncio.wait_for(first_running.wait(), timeout=5)
        # Drain the loop so job2's task ran as far as the lock allows.
        for _ in range(10):
            await asyncio.sleep(0)
        assert store.get_job(job1).status == JobStatus.RUNNING
        assert store.get_job(job2).status == JobStatus.PENDING

        release_first.set()
        await asyncio.wait_for(
            asyncio.gather(store.get_job(job1).task, store.get_job(job2).task),
            timeout=5,
        )
        assert prepare_order == [job1, job2]
        assert store.get_job(job1).status == JobStatus.COMPLETED
        assert store.get_job(job2).status == JobStatus.COMPLETED

    async def test_different_keys_run_concurrently(self, tmp_path: Path) -> None:
        store = JobStore(data_dir=tmp_path / "data")
        store.create_job("job-a", workflow="wf", workdir_key="key-a")
        store.create_job("job-b", workflow="wf", workdir_key="key-b")
        locks: dict[str, asyncio.Lock] = {}
        barrier = asyncio.Barrier(2)

        backend = AsyncMock()
        backend.prepare_keyed = _keyed_prepare_stub()
        backend.list_workflow_files = AsyncMock(return_value=[])

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            # Both monitors must be inside here at once, else this times out.
            await asyncio.wait_for(barrier.wait(), timeout=5)
            return 0

        backend.monitor = AsyncMock(side_effect=fake_monitor)

        await asyncio.gather(
            execute_job(
                store,
                backend,
                "job-a",
                "wf",
                ExecuteJobParams(workdir_key="key-a"),
                workdir_locks=locks,
            ),
            execute_job(
                store,
                backend,
                "job-b",
                "wf",
                ExecuteJobParams(workdir_key="key-b"),
                workdir_locks=locks,
            ),
        )

        assert store.get_job("job-a").status == JobStatus.COMPLETED
        assert store.get_job("job-b").status == JobStatus.COMPLETED


class TestWorkdirPathSchema:
    def test_key_and_path_together_rejected(self) -> None:
        with pytest.raises(ValidationError, match="mutually exclusive"):
            JobCreate(
                workflow="https://example.com/repo.git",
                workdir_key="proj-1",
                workdir_path="/srv/projects/proj-1",
            )

    def test_path_alone_accepted_with_local_workflow(self) -> None:
        job = JobCreate(workflow="/srv/projects/proj-1", workdir_path="/srv/p/proj-1")
        assert job.workdir_path == "/srv/p/proj-1"
        assert job.workdir_key is None

    def test_relative_path_rejected(self) -> None:
        with pytest.raises(ValidationError, match="absolute"):
            JobCreate(workflow="/srv/projects/proj-1", workdir_path="projects/proj-1")


class TestWorkdirPathSerialization:
    async def test_same_path_serializes(self, tmp_path: Path) -> None:
        path = str(tmp_path / "user-project")
        store = JobStore(data_dir=tmp_path / "data")
        store.create_job("job-a", workflow=path, workdir_path=path)
        store.create_job("job-b", workflow=path, workdir_path=path)
        locks: dict[str, asyncio.Lock] = {}
        prepare_order: list[str] = []
        first_running = asyncio.Event()
        release_first = asyncio.Event()

        backend = AsyncMock()
        backend.list_workflow_files = AsyncMock(return_value=[])

        async def fake_prepare_keyed(
            job_id: str,
            workdir_key: str | None,
            workflow: str,
            git_ref: str | None,
            *,
            workdir_path: str | None = None,
        ) -> KeyedPrepareResult:
            prepare_order.append(job_id)
            return KeyedPrepareResult(
                work_dir=workdir_path or "",
                git_ref=None,
                git_sha="abc123",
                git_dirty=False,
            )

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            if job_id == "job-a":
                first_running.set()
                await asyncio.wait_for(release_first.wait(), timeout=5)
            return 0

        backend.prepare_keyed = AsyncMock(side_effect=fake_prepare_keyed)
        backend.monitor = AsyncMock(side_effect=fake_monitor)

        task_a = asyncio.create_task(
            execute_job(
                store,
                backend,
                "job-a",
                path,
                ExecuteJobParams(workdir_path=path),
                workdir_locks=locks,
            )
        )
        await asyncio.wait_for(first_running.wait(), timeout=5)
        task_b = asyncio.create_task(
            execute_job(
                store,
                backend,
                "job-b",
                path,
                ExecuteJobParams(workdir_path=path),
                workdir_locks=locks,
            )
        )
        # Drain the loop so job-b ran as far as the path lock allows.
        for _ in range(10):
            await asyncio.sleep(0)
        assert prepare_order == ["job-a"]
        assert store.get_job("job-b").status == JobStatus.PENDING

        release_first.set()
        await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=5)

        assert prepare_order == ["job-a", "job-b"]
        assert list(locks) == [path]
        assert store.get_job("job-a").status == JobStatus.COMPLETED
        assert store.get_job("job-b").status == JobStatus.COMPLETED


class TestWorkdirPathRoute:
    async def test_unsupported_backend_returns_422(
        self, async_client, mock_backend, tmp_path
    ) -> None:
        mock_backend.accepts_workdir_key = False
        response = await async_client.post(
            "/jobs",
            json={"workflow": str(tmp_path), "workdir_path": str(tmp_path)},
        )
        assert response.status_code == 422
        assert "workdir_path" in response.json()["detail"]

    async def test_path_forwarded_to_prepare_keyed(
        self, async_client, store, mock_backend, tmp_path
    ) -> None:
        mock_backend.accepts_workdir_key = True
        mock_backend.prepare_keyed = AsyncMock(
            return_value=KeyedPrepareResult(
                work_dir=str(tmp_path),
                git_ref=None,
                git_sha="abc123",
                git_dirty=True,
            )
        )
        mock_backend.list_workflow_files = AsyncMock(return_value=[])

        response = await async_client.post(
            "/jobs",
            json={"workflow": str(tmp_path), "workdir_path": str(tmp_path)},
        )
        assert response.status_code == 201
        job_id = response.json()["job_id"]
        assert response.json()["workdir_path"] == str(tmp_path)
        assert response.json()["workdir_key"] is None

        await asyncio.wait_for(store.get_job(job_id).task, timeout=5)

        assert mock_backend.prepare_keyed.call_args.kwargs["workdir_path"] == str(
            tmp_path
        )
        record = store.get_job(job_id)
        assert record.workdir_path == str(tmp_path)
        assert record.git_sha == "abc123"
        assert record.git_dirty is True
        mock_backend.cleanup.assert_not_called()

    async def test_delete_never_removes_the_user_directory(
        self, async_client, store, mock_backend, tmp_path
    ) -> None:
        job_id = "path-del"
        record = store.create_job(
            job_id, workflow=str(tmp_path), workdir_path=str(tmp_path)
        )
        store.mark_finished(job_id, 0)
        record.work_dir = str(tmp_path)

        removed = asyncio.Event()

        async def fake_remove(job_id_arg: str, work_dir: str) -> None:
            removed.set()

        mock_backend.remove_control_files = AsyncMock(side_effect=fake_remove)

        response = await async_client.delete(f"/jobs/{job_id}")
        assert response.status_code == 200

        await asyncio.wait_for(removed.wait(), timeout=5)

        mock_backend.remove_control_files.assert_called_once_with(job_id, str(tmp_path))
        mock_backend.cleanup.assert_not_called()
        mock_backend.kill_in_place.assert_not_called()

    async def test_cancel_never_removes_the_user_directory(
        self, async_client, store, mock_backend, tmp_path
    ) -> None:
        mock_backend.accepts_workdir_key = True
        running = asyncio.Event()
        never = asyncio.Event()

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            running.set()
            await asyncio.wait_for(never.wait(), timeout=5)
            return 0

        mock_backend.prepare_keyed = AsyncMock(
            return_value=KeyedPrepareResult(
                work_dir=str(tmp_path),
                git_ref=None,
                git_sha="abc123",
                git_dirty=False,
            )
        )
        mock_backend.monitor = AsyncMock(side_effect=fake_monitor)
        mock_backend.list_workflow_files = AsyncMock(return_value=[])

        job_id = (
            await async_client.post(
                "/jobs",
                json={"workflow": str(tmp_path), "workdir_path": str(tmp_path)},
            )
        ).json()["job_id"]
        await asyncio.wait_for(running.wait(), timeout=5)

        response = await async_client.post(f"/jobs/{job_id}/cancel")
        assert response.status_code == 200
        for _ in range(10):
            await asyncio.sleep(0)

        mock_backend.cleanup.assert_not_called()
        mock_backend.kill_in_place.assert_called_once()
        assert mock_backend.kill_in_place.call_args.args[0] == job_id


class TestWorkdirKeyRoute:
    async def test_unsupported_backend_returns_422(self, async_client, mock_backend):
        mock_backend.accepts_workdir_key = False
        response = await async_client.post(
            "/jobs",
            json={
                "workflow": "https://github.com/org/repo.git",
                "workdir_key": "proj-1",
            },
        )
        assert response.status_code == 422
        assert "workdir_key" in response.json()["detail"]

    async def test_supported_backend_accepts_and_echoes_key(
        self, async_client, store, mock_backend
    ) -> None:
        mock_backend.accepts_workdir_key = True
        mock_backend.prepare_keyed.return_value = KeyedPrepareResult(
            work_dir="/workdirs/proj-1",
            git_ref=None,
            git_sha="abc123",
            git_dirty=False,
        )
        response = await async_client.post(
            "/jobs",
            json={
                "workflow": "https://github.com/org/repo.git",
                "workdir_key": "proj-1",
            },
        )
        assert response.status_code == 201
        assert response.json()["workdir_key"] == "proj-1"
        record = store.get_job(response.json()["job_id"])
        assert record.workdir_key == "proj-1"

    async def test_delete_terminal_keyed_job_scrubs_without_kill(
        self, async_client, store, mock_backend, tmp_path
    ) -> None:
        job_id = "keyed-del"
        record = store.create_job(
            job_id,
            workflow="https://github.com/org/repo.git",
            workdir_key="proj-1",
        )
        store.mark_finished(job_id, 0)
        record.work_dir = str(tmp_path / "workdirs" / "proj-1")

        removed = asyncio.Event()

        async def fake_remove(job_id_arg: str, work_dir: str) -> None:
            removed.set()

        mock_backend.remove_control_files = AsyncMock(side_effect=fake_remove)

        response = await async_client.delete(f"/jobs/{job_id}")
        assert response.status_code == 200

        await asyncio.wait_for(removed.wait(), timeout=5)

        mock_backend.remove_control_files.assert_called_once_with(
            job_id, record.work_dir
        )
        mock_backend.kill_in_place.assert_not_called()
        mock_backend.cleanup.assert_not_called()
        mock_backend.cleanup_in_place.assert_not_called()


class TestKeyedCancelCleanup:
    async def test_cancel_kills_job_and_spares_successor_files(
        self, async_client, store, mock_backend
    ) -> None:
        mock_backend.accepts_workdir_key = True
        prepare_order: list[str] = []
        first_running = asyncio.Event()
        second_running = asyncio.Event()
        release_second = asyncio.Event()
        kill_grace = asyncio.Event()
        kill_finished = asyncio.Event()
        never = asyncio.Event()

        prepare_stub = _keyed_prepare_stub()

        async def fake_prepare_keyed(
            job_id: str,
            workdir_key: str | None,
            workflow: str,
            git_ref: str | None,
            *,
            workdir_path: str | None = None,
        ) -> KeyedPrepareResult:
            prepare_order.append(job_id)
            return await prepare_stub(job_id, workdir_key, workflow, git_ref)

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            if job_id == prepare_order[0]:
                first_running.set()
                # Only the route cancel ends this wait.
                await asyncio.wait_for(never.wait(), timeout=5)
            second_running.set()
            await asyncio.wait_for(release_second.wait(), timeout=5)
            return 0

        async def fake_kill(job_id: str, work_dir: str) -> None:
            # Models the SIGTERM to SIGKILL grace window.
            await asyncio.wait_for(kill_grace.wait(), timeout=5)
            kill_finished.set()

        mock_backend.prepare_keyed = AsyncMock(side_effect=fake_prepare_keyed)
        mock_backend.monitor = AsyncMock(side_effect=fake_monitor)
        mock_backend.kill_in_place = AsyncMock(side_effect=fake_kill)
        mock_backend.list_workflow_files = AsyncMock(return_value=[])

        body = {"workflow": "https://github.com/org/repo.git", "workdir_key": "proj-1"}
        job1 = (await async_client.post("/jobs", json=body)).json()["job_id"]
        job2 = (await async_client.post("/jobs", json=body)).json()["job_id"]

        await asyncio.wait_for(first_running.wait(), timeout=5)

        response = await async_client.post(f"/jobs/{job1}/cancel")
        assert response.status_code == 200
        assert response.json()["status"] == "CANCELLED"

        # The successor takes the key while the kill grace window is open.
        await asyncio.wait_for(second_running.wait(), timeout=5)
        mock_backend.kill_in_place.assert_called_once()
        assert mock_backend.kill_in_place.call_args.args[0] == job1

        kill_grace.set()
        await asyncio.wait_for(kill_finished.wait(), timeout=5)
        # Give the finished cleanup task room to misbehave if it would.
        for _ in range(10):
            await asyncio.sleep(0)

        mock_backend.remove_control_files.assert_not_called()
        assert store.get_job(job2).status == JobStatus.RUNNING

        release_second.set()
        await asyncio.wait_for(store.get_job(job2).task, timeout=5)
        assert store.get_job(job2).status == JobStatus.COMPLETED
        assert store.get_job(job1).status == JobStatus.CANCELLED

        # The deferred scrub runs only once the key lock is free again.
        for _ in range(10):
            await asyncio.sleep(0)
        mock_backend.remove_control_files.assert_called_once()
        assert mock_backend.remove_control_files.call_args.args[0] == job1

    async def test_cancel_without_successor_scrubs_control_files(
        self, async_client, store, mock_backend
    ) -> None:
        mock_backend.accepts_workdir_key = True
        running = asyncio.Event()
        never = asyncio.Event()
        removed = asyncio.Event()

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            running.set()
            await asyncio.wait_for(never.wait(), timeout=5)
            return 0

        async def fake_remove(job_id: str, work_dir: str) -> None:
            removed.set()

        mock_backend.prepare_keyed = _keyed_prepare_stub()
        mock_backend.monitor = AsyncMock(side_effect=fake_monitor)
        mock_backend.remove_control_files = AsyncMock(side_effect=fake_remove)
        mock_backend.list_workflow_files = AsyncMock(return_value=[])

        body = {"workflow": "https://github.com/org/repo.git", "workdir_key": "proj-1"}
        job_id = (await async_client.post("/jobs", json=body)).json()["job_id"]

        await asyncio.wait_for(running.wait(), timeout=5)

        response = await async_client.post(f"/jobs/{job_id}/cancel")
        assert response.status_code == 200

        await asyncio.wait_for(removed.wait(), timeout=5)

        mock_backend.kill_in_place.assert_called_once()
        assert mock_backend.kill_in_place.call_args.args[0] == job_id
        mock_backend.remove_control_files.assert_called_once()
        assert store.get_job(job_id).status == JobStatus.CANCELLED
