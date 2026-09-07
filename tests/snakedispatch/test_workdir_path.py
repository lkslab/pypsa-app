from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from snakedispatch.backends.base import CONTROL_DIR, InPlacePrepareResult
from snakedispatch.backends.local import LocalBackend
from snakedispatch.config import LocalConfig
from snakedispatch.models import JobCreate, JobStatus
from snakedispatch.store import JobStore
from snakedispatch.tasks import ExecuteJobParams, execute_job, try_cleanup_keyed_job
from tests.helpers.git import git

if TYPE_CHECKING:
    from pathlib import Path


class TestWorkdirPathSchema:
    def test_path_with_git_ref_rejected(self) -> None:
        with pytest.raises(ValidationError, match="git_ref"):
            JobCreate(
                workflow="/srv/projects/proj-1",
                workdir_path="/srv/p/proj-1",
                git_ref="main",
            )

    def test_path_alone_accepted_with_local_workflow(self) -> None:
        job = JobCreate(workflow="/srv/projects/proj-1", workdir_path="/srv/p/proj-1")
        assert job.workdir_path == "/srv/p/proj-1"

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

        async def fake_prepare_in_place(
            job_id: str, workdir_path: str
        ) -> InPlacePrepareResult:
            prepare_order.append(job_id)
            return InPlacePrepareResult(
                work_dir=workdir_path, git_ref=None, git_sha="abc123", git_dirty=False
            )

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            if job_id == "job-a":
                first_running.set()
                await asyncio.wait_for(release_first.wait(), timeout=5)
            return 0

        backend.prepare_in_place = AsyncMock(side_effect=fake_prepare_in_place)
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
        mock_backend.accepts_workdir_path = False
        response = await async_client.post(
            "/jobs",
            json={"workflow": str(tmp_path), "workdir_path": str(tmp_path)},
        )
        assert response.status_code == 422
        assert "workdir_path" in response.json()["detail"]

    async def test_path_forwarded_to_prepare_in_place(
        self, async_client, store, mock_backend, tmp_path
    ) -> None:
        mock_backend.accepts_workdir_path = True
        mock_backend.prepare_in_place = AsyncMock(
            return_value=InPlacePrepareResult(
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
        assert "workdir_key" not in response.json()

        await asyncio.wait_for(store.get_job(job_id).task, timeout=5)

        assert mock_backend.prepare_in_place.call_args.args == (job_id, str(tmp_path))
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
        mock_backend.accepts_workdir_path = True
        running = asyncio.Event()
        never = asyncio.Event()

        async def fake_monitor(
            job_id: str, work_dir: str, log_callback, byte_offset: int = 0
        ) -> int:
            running.set()
            await asyncio.wait_for(never.wait(), timeout=5)
            return 0

        mock_backend.prepare_in_place = AsyncMock(
            return_value=InPlacePrepareResult(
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


class TestInPlaceCleanup:
    async def test_cleanup_keeps_directory_and_non_control_files(
        self, tmp_path: Path
    ) -> None:
        checkout = tmp_path / "user-project"
        checkout.mkdir()
        git("init", "-b", "main", cwd=checkout)
        (checkout / "Snakefile").write_text("rule all: pass\n")
        git("add", ".", cwd=checkout)
        git("commit", "-m", "initial", cwd=checkout)

        backend = LocalBackend(LocalConfig(scratch_dir=str(tmp_path / "scratch")))
        await backend.prepare_in_place("job-1", str(checkout))
        control = checkout / CONTROL_DIR
        control.mkdir(parents=True, exist_ok=True)
        (checkout / "results.csv").write_text("a,b\n")
        (control / ".pid").write_text("999999999")
        (control / ".exitcode").write_text("0")

        await try_cleanup_keyed_job(
            backend, "job-1", str(checkout), str(checkout), {}, kill=True
        )

        assert checkout.exists()
        assert (checkout / "Snakefile").exists()
        assert (checkout / "results.csv").read_text() == "a,b\n"
        assert not (control / ".pid").exists()
        assert not (control / ".exitcode").exists()
