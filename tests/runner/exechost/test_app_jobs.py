"""The `/jobs` routes over a `ShellBackend` on a fake transport."""

from __future__ import annotations

from typing import TYPE_CHECKING

from runner import control
from runner.backend import RunnerBusyError
from runner.transport import CommandResult, TransportError
from tests.runner.exechost.helpers import WORKDIR, SpawningTransport, backend, client

if TYPE_CHECKING:
    from runner.models import JobCreate


def _git_ready(transport: SpawningTransport) -> None:
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")


async def test_put_twice_is_201_then_200() -> None:
    transport = SpawningTransport()
    _git_ready(transport)
    async with client(backend(transport)) as http:
        first = await http.put("/jobs/job-1", json={"workdir_path": WORKDIR})
        second = await http.put("/jobs/job-1", json={"workdir_path": WORKDIR})

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["job_id"] == "job-1"


async def test_status_tail_cancel_delete_round_trip() -> None:
    transport = SpawningTransport()
    _git_ready(transport)
    console = str(control.control_file(WORKDIR, "job-1", control.CONSOLE_LOG))
    async with client(backend(transport)) as http:
        await http.put("/jobs/job-1", json={"workdir_path": WORKDIR})
        transport.files[console] = b"hello\n"
        status = await http.get("/jobs/job-1", params={"workdir": WORKDIR})
        tail = await http.get(
            "/jobs/job-1/tail",
            params={"workdir": WORKDIR, "stream": "console", "offset": 0, "limit": 99},
        )
        cancel = await http.post("/jobs/job-1/cancel", params={"workdir": WORKDIR})
        deleted = await http.delete("/jobs/job-1", params={"workdir": WORKDIR})

    assert status.json()["state"] == "running"
    assert tail.json()["data"] == "hello\n"
    assert cancel.status_code == 200
    assert deleted.status_code == 204


async def test_unknown_job_is_404() -> None:
    async with client() as http:
        response = await http.get("/jobs/nope", params={"workdir": WORKDIR})

    assert response.status_code == 404
    assert response.json()["error"] == "JobNotFoundError"


async def test_running_sibling_is_409() -> None:
    transport = SpawningTransport()
    _git_ready(transport)
    sibling = str(control.control_file(WORKDIR, "job-0", control.RUN_SCRIPT))
    transport.files[sibling] = b"#!/bin/bash\n"
    transport.files[sibling.rsplit("/", 1)[0] + f"/{control.PID_FILE}"] = b"1"
    transport.alive_jobs.add("job-0")
    async with client(backend(transport)) as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": WORKDIR})

    assert response.status_code == 409
    assert response.json()["error"] == "WorkdirBusyError"


async def test_runner_busy_is_503() -> None:
    class Busy:
        async def create(self, job_id: str, spec: JobCreate) -> None:
            raise RunnerBusyError

        async def start(self) -> None: ...
        async def stop(self) -> None: ...

    async with client(Busy()) as http:  # type: ignore[arg-type]
        response = await http.put("/jobs/job-1", json={"workdir_path": WORKDIR})

    assert response.status_code == 503
    assert response.json()["error"] == "RunnerBusyError"


def test_error_body_round_trips_through_exception_for() -> None:
    from runner.exechost.wire import ErrorBody, error_body, exception_for
    from runner.percall.executor import VmStartError

    mapped = error_body(VmStartError("boom"))
    assert mapped is not None
    status, body = mapped

    rebuilt = exception_for(body)

    assert status == 502
    assert isinstance(rebuilt, VmStartError)
    assert rebuilt.detail == "boom"
    assert type(exception_for(ErrorBody(error="Nope", detail="x"))) is TransportError
