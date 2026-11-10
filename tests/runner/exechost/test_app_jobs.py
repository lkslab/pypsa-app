"""The `/jobs` routes over a `ShellBackend` on a fake transport."""

from __future__ import annotations

from typing import TYPE_CHECKING

from runner import control
from runner.errors import RunnerBusyError, TransportError, VmBusyError, VmStartError
from runner.exechost.wire import ERROR_STATUS, ErrorBody, error_body, exception_for
from runner.transport import CommandResult
from tests.runner.exechost.helpers import (
    backend,
    workdir,
)
from tests.support.fakes.exec_host import exec_host_http
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from pathlib import Path

    from runner.models import JobCreate


def _git_ready(transport: FakeTransport) -> None:
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")


async def test_put_twice_is_201_then_200(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
    _git_ready(transport)
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        first = await http.put("/jobs/job-1", json={"workdir_path": wd})
        second = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["job_id"] == "job-1"
    assert first.json()["state"] == "queued"


async def test_status_tail_cancel_delete_round_trip(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
    _git_ready(transport)
    console = str(control.control_file(wd, "job-1", control.CONSOLE_LOG))
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        await http.put("/jobs/job-1", json={"workdir_path": wd})
        transport.files[console] = b"hello\n"
        status = await http.get("/jobs/job-1", params={"workdir": wd})
        tail = await http.get(
            "/jobs/job-1/tail",
            params={"workdir": wd, "stream": "console", "offset": 0, "limit": 99},
        )
        cancel = await http.post("/jobs/job-1/cancel", params={"workdir": wd})
        deleted = await http.delete("/jobs/job-1", params={"workdir": wd})

    assert status.json()["state"] == "running"
    assert tail.json()["data"] == "hello\n"
    assert cancel.status_code == 200
    assert deleted.status_code == 204


async def test_status_of_a_corrupt_exit_file_is_200_exited(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport()
    transport.files[str(control.control_file(wd, "job-1", control.RUN_SCRIPT))] = (
        b"#!/bin/bash\n"
    )
    transport.files[str(control.control_file(wd, "job-1", control.EXIT_FILE))] = (
        b"garbage"
    )
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        response = await http.get("/jobs/job-1", params={"workdir": wd})

    assert response.status_code == 200
    assert response.json()["state"] == "exited"
    assert response.json()["exit_code"] is None


async def test_unknown_job_is_404(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.get("/jobs/nope", params={"workdir": wd})

    assert response.status_code == 404
    assert response.json()["error"] == "JobNotFoundError"


async def test_running_sibling_is_409(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
    _git_ready(transport)
    sibling = str(control.control_file(wd, "job-0", control.RUN_SCRIPT))
    transport.files[sibling] = b"#!/bin/bash\n"
    transport.files[sibling.rsplit("/", 1)[0] + f"/{control.PID_FILE}"] = b"1"
    transport.alive_jobs.add("job-0")
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert response.status_code == 409
    assert response.json()["error"] == "WorkdirBusyError"


async def test_runner_busy_is_503(tmp_path: Path) -> None:
    wd = workdir(tmp_path)

    class Busy:
        async def create(self, job_id: str, spec: JobCreate) -> None:
            raise RunnerBusyError

        async def start(self) -> None: ...
        async def stop(self) -> None: ...

    async with exec_host_http(Busy(), projects_root=tmp_path) as http:  # type: ignore[arg-type]
        response = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert response.status_code == 503
    assert response.json()["error"] == "RunnerBusyError"


def test_error_body_round_trips_through_exception_for() -> None:
    mapped = error_body(VmStartError("boom"))
    assert mapped is not None
    status, body = mapped

    rebuilt = exception_for(body)

    assert status == 502
    assert isinstance(rebuilt, VmStartError)
    assert rebuilt.detail == "boom"
    assert type(exception_for(ErrorBody(error="Nope", detail="x"))) is TransportError


async def test_health_reports_a_degraded_transport(tmp_path: Path) -> None:
    transport = FakeTransport(live_on_spawn=True)
    transport.probe_detail = "KVM is not available on this host"
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        response = await http.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["transport"] is False
    assert body["detail"] == "KVM is not available on this host"


def test_error_body_maps_both_busy_errors_to_503() -> None:
    runner_busy = error_body(RunnerBusyError())
    vm_busy = error_body(VmBusyError("x"))

    assert runner_busy is not None
    assert runner_busy[0] == 503
    assert runner_busy[1].error == "RunnerBusyError"
    assert vm_busy is not None
    assert vm_busy[0] == 503
    assert vm_busy[1].error == "VmBusyError"


def test_exception_for_rebuilds_every_table_class() -> None:
    for cls in ERROR_STATUS:
        rebuilt = exception_for(ErrorBody(error=cls.__name__, detail="d"))
        assert type(rebuilt) is cls
