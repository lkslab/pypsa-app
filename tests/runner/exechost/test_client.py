"""`ExecHostClient` and `RemoteRuntime` against the exec-host app over ASGI."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from runner import control
from runner.backend import JobNotFoundError, RunnerBusyError, WorkdirBusyError
from runner.envstore import EnvInstallError
from runner.exechost.app import create_app
from runner.exechost.client import ExecHostClient, RemoteRuntime
from runner.exechost.wire import PathOutsideRootError
from runner.models import JobCreate
from runner.percall.executor import (
    ExecResult,
    Executor,
    VmBusyError,
    WriteRefusedError,
)
from runner.percall.runtime import ProcessRuntime, RuntimeHealth
from runner.transport import CommandResult, TransportError
from tests.helpers.exec_host_asgi import ExecutorRuntime
from tests.runner.exechost.helpers import (
    SECRET,
    SpawningTransport,
    backend,
    backend_with_envs,
    env_store,
    project_with_lock,
    settings,
    workdir,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from runner.protocols import JobSurface


def _git_ready(transport: SpawningTransport) -> None:
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")


@asynccontextmanager
async def _client(
    tmp_path: Path,
    transport: SpawningTransport | None = None,
    executor: object | None = None,
    secret: str = SECRET,
    shell: JobSurface | None = None,
) -> AsyncIterator[ExecHostClient]:
    runtime = ProcessRuntime()
    if executor is not None:
        runtime = ExecutorRuntime(executor)
    app = create_app(
        settings(tmp_path), shell=shell or backend(transport), runtime=runtime
    )
    async with app.router.lifespan_context(app):
        http = ExecHostClient(
            "http://exec-host", secret, transport=httpx.ASGITransport(app=app)
        )
        try:
            yield http
        finally:
            await http.stop()


class _Scripted:
    def __init__(self, items: list[str | ExecResult], then: Exception | None = None):
        self.items = items
        self.then = then

    async def stream(
        self, *args: object, **kwargs: object
    ) -> AsyncGenerator[str | ExecResult]:
        for item in self.items:
            yield item
        if self.then is not None:
            raise self.then

    async def run(self, *args: object, **kwargs: object) -> ExecResult:
        raise VmBusyError("no slot")

    async def write_text(self, *args: object, **kwargs: object) -> None:
        raise WriteRefusedError("/x")


_OK = ExecResult(stdout="", stderr="", exit_code=0, truncated=False, timed_out=False)


def test_client_satisfies_both_protocols() -> None:
    client = ExecHostClient("http://x", SECRET)
    _: JobSurface = client
    __: Executor = client


async def test_job_methods_round_trip(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = SpawningTransport()
    _git_ready(transport)
    console = str(control.control_file(wd, "job-1", control.CONSOLE_LOG))
    async with _client(tmp_path, transport) as client:
        spec = JobCreate(workdir_path=wd)
        status, created = await client.create("job-1", spec)
        _, again = await client.create("job-1", spec)
        transport.files[console] = b"hello\n"
        got = await client.status("job-1", wd)
        tail = await client.tail("job-1", wd, "console", 0, 99)
        cancelled = await client.cancel("job-1", wd)
        await client.delete("job-1", wd)
        health = await client.health()

    assert (created, again) == (True, False)
    assert status.job_id == "job-1"
    assert got.state == "running"
    assert tail.data == "hello\n"
    assert cancelled.job_id == "job-1"
    assert health.status


async def test_unknown_job_reraises_job_not_found(tmp_path: Path) -> None:
    async with _client(tmp_path) as client:
        with pytest.raises(JobNotFoundError):
            await client.status("nope", workdir(tmp_path))


async def test_running_sibling_reraises_workdir_busy(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = SpawningTransport()
    _git_ready(transport)
    sibling = str(control.control_file(wd, "job-0", control.RUN_SCRIPT))
    transport.files[sibling] = b"#!/bin/bash\n"
    transport.files[sibling.rsplit("/", 1)[0] + f"/{control.PID_FILE}"] = b"1"
    transport.alive_jobs.add("job-0")
    async with _client(tmp_path, transport) as client:
        with pytest.raises(WorkdirBusyError):
            await client.create("job-1", JobCreate(workdir_path=wd))


async def test_runner_busy_reraises(tmp_path: Path) -> None:
    class Busy(SpawningTransport):
        async def spawn_detached(self, *args: Any, **kwargs: Any) -> None:
            raise RunnerBusyError("full")

    transport = Busy()
    _git_ready(transport)
    async with _client(tmp_path, transport) as client:
        with pytest.raises(RunnerBusyError):
            await client.create("job-1", JobCreate(workdir_path=workdir(tmp_path)))


async def test_unreachable_host_is_transport_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = ExecHostClient(
        "http://nowhere", SECRET, transport=httpx.MockTransport(refuse)
    )
    with pytest.raises(TransportError):
        await client.start()
    with pytest.raises(TransportError):
        await client.status("j", "/w")
    with pytest.raises(TransportError):
        await client.run(["true"], tmp_cwd(), 1, 1)
    with pytest.raises(TransportError):
        [i async for i in client.stream(["true"], tmp_cwd(), 1, 1)]
    await client.stop()


def tmp_cwd() -> Path:
    return Path("/w")


async def test_non_json_error_body_names_status() -> None:
    client = ExecHostClient(
        "http://x",
        SECRET,
        transport=httpx.MockTransport(lambda _r: httpx.Response(502, text="bad gw")),
    )
    with pytest.raises(TransportError, match="502"):
        await client.status("j", "/w")
    await client.stop()


async def test_run_returns_exec_result(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path) as client:
        result = await client.run(["echo", "hi"], project, 10, 10_000)

    assert isinstance(result, ExecResult)
    assert result.stdout == "hi\n"


async def test_stream_yields_lines_then_result(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path) as client:
        items = [
            i async for i in client.stream(["printf", "a\\nb\\n"], project, 10, 99)
        ]

    assert all(isinstance(i, str) for i in items[:-1])
    assert "".join(str(i) for i in items[:-1]).replace("\n", "") == "ab"
    assert isinstance(items[-1], ExecResult)


async def test_mid_stream_error_line_reraises(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    executor = _Scripted(["x\n"], then=VmBusyError("late"))
    async with _client(tmp_path, executor=executor) as client:
        stream = client.stream(["true"], project, 10, 99)
        seen = [await anext(stream)]
        with pytest.raises(VmBusyError, match="late"):
            await anext(stream)

    assert seen == ["x\n"]


async def test_failure_before_first_line_reraises(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path, executor=_Scripted([], then=VmBusyError("n"))) as c:
        with pytest.raises(VmBusyError):
            [i async for i in c.stream(["true"], project, 10, 99)]


async def test_write_text_refusal_is_write_refused(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path, executor=_Scripted([])) as client:
        with pytest.raises(WriteRefusedError):
            await client.write_text("/x", "c", project)


async def test_write_text_outside_root_is_refused(tmp_path: Path) -> None:
    async with _client(tmp_path) as client:
        with pytest.raises(PathOutsideRootError, match="inside the projects root"):
            await client.write_text("a", "c", tmp_path.parent)


async def test_wrong_secret_is_transport_error_not_crash(tmp_path: Path) -> None:
    async with _client(tmp_path, secret="wrong") as client:
        with pytest.raises(TransportError):
            await client.status("j", workdir(tmp_path))


async def test_early_aclose_closes_the_response() -> None:
    closed: list[bool] = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'{"line": "one"}\n'
            yield b'{"line": "two"}\n'

        async def aclose(self) -> None:
            closed.append(True)

    transport = httpx.MockTransport(lambda _r: httpx.Response(200, stream=Body()))
    client = ExecHostClient("http://x", SECRET, transport=transport)
    stream = client.stream(["true"], tmp_cwd(), 1, 1)
    assert await anext(stream) == "one"
    await stream.aclose()
    await client.stop()

    assert closed == [True]


async def test_remote_runtime_warns_when_unreachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = ExecHostClient("http://x", SECRET, transport=httpx.MockTransport(refuse))
    runtime = RemoteRuntime(client)
    with caplog.at_level(logging.WARNING):
        await runtime.start()

    assert "exec host not reachable" in caplog.text
    assert runtime.health() == RuntimeHealth(runtime="exec-host", image_digest=None)
    assert runtime.name == "exec-host"
    assert runtime.exec_allowed
    assert runtime.executor() is client
    await runtime.stop()


async def test_remote_runtime_reports_digest() -> None:
    body = json.dumps(
        {
            "status": "ok",
            "transport": True,
            "runtime": "unsafe-process",
            "image_digest": "sha256:abc",
        }
    )
    client = ExecHostClient(
        "http://x",
        SECRET,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=body.encode())
        ),
    )
    runtime = RemoteRuntime(client)
    await runtime.start()
    try:
        assert client.image_digest == "sha256:abc"
        assert runtime.health().image_digest == "sha256:abc"
    finally:
        await runtime.stop()


def _ndjson_client(body: bytes) -> ExecHostClient:
    return ExecHostClient(
        "http://x",
        SECRET,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=body)),
    )


async def test_stream_non_json_line_is_transport_error() -> None:
    client = _ndjson_client(b'{"line": "one"}\n{"line": "tw\n')
    stream = client.stream(["true"], tmp_cwd(), 1, 1)
    assert await anext(stream) == "one"
    with pytest.raises(TransportError, match="non-JSON"):
        await anext(stream)
    await client.stop()


async def test_stream_unknown_key_line_is_transport_error() -> None:
    client = _ndjson_client(b'{"mystery": 1}\n')
    with pytest.raises(TransportError, match="unexpected"):
        [i async for i in client.stream(["true"], tmp_cwd(), 1, 1)]
    await client.stop()


async def test_stream_malformed_result_and_error_are_transport_errors() -> None:
    for body in (b'{"result": {"stdout": 1}}\n', b'{"error": {"nope": 1}}\n'):
        client = _ndjson_client(body)
        with pytest.raises(TransportError, match="malformed"):
            [i async for i in client.stream(["true"], tmp_cwd(), 1, 1)]
        await client.stop()


async def test_job_surface_calls_have_a_bounded_read_timeout() -> None:
    def never_answers(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("stalled", request=request)

    client = ExecHostClient(
        "http://x", SECRET, transport=httpx.MockTransport(never_answers)
    )
    with pytest.raises(TransportError):
        await client.status("j", "/w")
    with pytest.raises(TransportError):
        await client.health()
    await client.stop()


async def test_read_timeout_is_bounded_on_jobs_and_health_but_not_on_calls() -> None:
    seen: dict[str, float | None] = {}

    def record(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.extensions["timeout"]["read"]
        if request.url.path == "/calls/run":
            body = _OK.model_dump()
        else:
            body = {"status": "ok", "transport": True, "runtime": "disabled"}
        return httpx.Response(200, json=body)

    client = ExecHostClient("http://x", SECRET, transport=httpx.MockTransport(record))
    await client.health()
    await client.run(["true"], tmp_cwd(), 1, 1)
    await client.stop()

    assert seen["/health"] == 30.0
    assert seen["/calls/run"] is None


async def test_ensure_env_round_trips_the_ref(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store, layout = env_store(tmp_path)
    proj = project_with_lock(root)
    async with _client(root, shell=backend_with_envs(store)) as client:
        ref = await client.ensure_env(str(proj))

    assert ref.manifest_path == f"{layout.envs_dir}/{ref.hash}/pixi.toml"


async def test_failed_install_reraises_env_install_error_with_detail(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store, _ = env_store(tmp_path, install_exit_code=3)
    proj = project_with_lock(root)
    async with _client(root, shell=backend_with_envs(store)) as client:
        with pytest.raises(EnvInstallError, match="exit 3"):
            await client.ensure_env(str(proj))


async def test_remote_runtime_serves_the_client_as_its_env_surface() -> None:
    client = ExecHostClient("http://x", SECRET)
    assert RemoteRuntime(client).envs() is client
