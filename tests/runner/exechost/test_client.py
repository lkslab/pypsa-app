"""`ExecHostClient` against the exec-host app over ASGI."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from runner import control
from runner.backend import ShellBackend
from runner.calls.call import Call, ExecResult
from runner.calls.runtime import ProcessRuntime
from runner.config import RunnerConfig
from runner.errors import (
    EnvInstallError,
    JobNotFoundError,
    RunnerBusyError,
    RuntimeUnavailableError,
    TransportError,
    VmBusyError,
    WorkdirBusyError,
)
from runner.exechost.app import create_app
from runner.exechost.client import ExecHostClient
from runner.models import JobCreate, UsageSample
from runner.transport import CommandResult
from tests.runner.exechost.helpers import (
    SECRET,
    backend,
    backend_with_envs,
    env_store,
    project_with_lock,
    settings,
    workdir,
)
from tests.support.fakes.exec_host import ExecutorRuntime
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from runner.calls.executor import Executor
    from runner.protocols import JobSurface


def _git_ready(transport: FakeTransport) -> None:
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")


@asynccontextmanager
async def _client(
    tmp_path: Path,
    transport: FakeTransport | None = None,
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


_OK = ExecResult(stdout="", stderr="", exit_code=0, truncated=False, timed_out=False)


def test_client_satisfies_both_protocols() -> None:
    client = ExecHostClient("http://x", SECRET)
    _: JobSurface = client
    __: Executor = client


async def test_job_methods_round_trip(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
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
    transport = FakeTransport(live_on_spawn=True)
    _git_ready(transport)
    sibling = str(control.control_file(wd, "job-0", control.RUN_SCRIPT))
    transport.files[sibling] = b"#!/bin/bash\n"
    transport.files[sibling.rsplit("/", 1)[0] + f"/{control.PID_FILE}"] = b"1"
    transport.alive_jobs.add("job-0")
    async with _client(tmp_path, transport) as client:
        with pytest.raises(WorkdirBusyError):
            await client.create("job-1", JobCreate(workdir_path=wd))


async def test_runner_busy_reraises(tmp_path: Path) -> None:
    class Busy(FakeTransport):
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
        [i async for i in client.stream(_call(["true"], tmp_cwd(), 1, 1))]
    await client.stop()


def _call(argv: list[str], cwd: Path, timeout: int, output_cap: int) -> Call:
    return Call(argv=argv, cwd=cwd, timeout=timeout, output_cap=output_cap)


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


async def test_stream_yields_lines_then_result(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path) as client:
        items = [
            i
            async for i in client.stream(_call(["printf", "a\\nb\\n"], project, 10, 99))
        ]

    assert all(isinstance(i, str) for i in items[:-1])
    assert "".join(str(i) for i in items[:-1]).replace("\n", "") == "ab"
    assert isinstance(items[-1], ExecResult)


async def test_mid_stream_error_line_reraises(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    executor = _Scripted(["x\n"], then=VmBusyError("late"))
    async with _client(tmp_path, executor=executor) as client:
        stream = client.stream(_call(["true"], project, 10, 99))
        seen = [await anext(stream)]
        with pytest.raises(VmBusyError, match="late"):
            await anext(stream)

    assert seen == ["x\n"]


async def test_failure_before_first_line_reraises(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path, executor=_Scripted([], then=VmBusyError("n"))) as c:
        with pytest.raises(VmBusyError):
            [i async for i in c.stream(_call(["true"], project, 10, 99))]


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
    stream = client.stream(_call(["true"], tmp_cwd(), 1, 1))
    assert await anext(stream) == "one"
    await stream.aclose()
    await client.stop()

    assert closed == [True]


async def test_start_raises_transport_error_when_unreachable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = ExecHostClient("http://x", SECRET, transport=httpx.MockTransport(refuse))
    with pytest.raises(TransportError):
        await client.start()
    assert client.image_digest is None
    await client.stop()


async def test_start_records_the_hosts_image_digest() -> None:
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
    await client.start()
    try:
        assert client.image_digest == "sha256:abc"
    finally:
        await client.stop()


_TRUE_CALL = Call(argv=["true"], cwd=Path("/work"), timeout=5, output_cap=1024)


def _unsafe_host(seen: list[str]) -> httpx.MockTransport:
    """A host whose `/health` reports unsafe-process, recording every request."""
    body = {"status": "ok", "transport": True, "runtime": "unsafe-process"}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path == "/health":
            return httpx.Response(200, json=body)
        return httpx.Response(200, json={})

    return httpx.MockTransport(handle)


async def test_start_refuses_a_host_reporting_another_runtime() -> None:
    seen: list[str] = []
    client = ExecHostClient(
        "http://x", SECRET, transport=_unsafe_host(seen), expected_runtime="microvm"
    )
    try:
        with pytest.raises(RuntimeUnavailableError, match="unsafe-process"):
            await client.start()
    finally:
        await client.stop()


async def test_unstarted_client_sends_no_work_to_a_mismatched_host() -> None:
    seen: list[str] = []
    client = ExecHostClient(
        "http://x", SECRET, transport=_unsafe_host(seen), expected_runtime="microvm"
    )
    try:
        with pytest.raises(RuntimeUnavailableError):
            await client.ensure_env("/work/project")
        with pytest.raises(RuntimeUnavailableError):
            await client.create("job-1", JobCreate(workdir_path="/work/project"))
        with pytest.raises(RuntimeUnavailableError):
            async for _ in client.stream(_TRUE_CALL):
                pass
    finally:
        await client.stop()
    assert set(seen) == {"GET /health"}


async def test_a_host_that_drops_out_is_checked_again_on_return() -> None:
    seen: list[str] = []
    state = {"runtime": "microvm", "up": True}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if not state["up"]:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/health":
            body = {"status": "ok", "transport": True, "runtime": state["runtime"]}
            return httpx.Response(200, json=body)
        return httpx.Response(200, json={"workdir": "/work/project"})

    client = ExecHostClient(
        "http://x",
        SECRET,
        transport=httpx.MockTransport(handle),
        expected_runtime="microvm",
    )
    try:
        await client.start()
        state["up"] = False
        with pytest.raises(TransportError):
            await client.status("job-1", "/work/project")
        state.update(up=True, runtime="unsafe-process")
        seen.clear()
        with pytest.raises(RuntimeUnavailableError):
            await client.ensure_env("/work/project")
    finally:
        await client.stop()
    assert seen == ["GET /health"]


def _ndjson_client(body: bytes) -> ExecHostClient:
    return ExecHostClient(
        "http://x",
        SECRET,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=body)),
    )


async def test_stream_non_json_line_is_transport_error() -> None:
    client = _ndjson_client(b'{"line": "one"}\n{"line": "tw\n')
    stream = client.stream(_call(["true"], tmp_cwd(), 1, 1))
    assert await anext(stream) == "one"
    with pytest.raises(TransportError, match="non-JSON"):
        await anext(stream)
    await client.stop()


async def test_stream_unknown_key_line_is_transport_error() -> None:
    client = _ndjson_client(b'{"mystery": 1}\n')
    with pytest.raises(TransportError, match="unexpected"):
        [i async for i in client.stream(_call(["true"], tmp_cwd(), 1, 1))]
    await client.stop()


async def test_stream_malformed_result_and_error_are_transport_errors() -> None:
    for body in (b'{"result": {"stdout": 1}}\n', b'{"error": {"nope": 1}}\n'):
        client = _ndjson_client(body)
        with pytest.raises(TransportError, match="malformed"):
            [i async for i in client.stream(_call(["true"], tmp_cwd(), 1, 1))]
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
        if request.url.path == "/calls/stream":
            return httpx.Response(200, text=json.dumps({"result": _OK.model_dump()}))
        body = {"status": "ok", "transport": True, "runtime": "disabled"}
        return httpx.Response(200, json=body)

    client = ExecHostClient("http://x", SECRET, transport=httpx.MockTransport(record))
    await client.health()
    [i async for i in client.stream(_call(["true"], tmp_cwd(), 1, 1))]
    await client.stop()

    assert seen["/health"] == 30.0
    assert seen["/calls/stream"] is None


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


async def test_stream_sends_the_call_as_the_body_with_stdin(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    async with _client(tmp_path) as client:
        items = [
            i
            async for i in client.stream(
                Call(
                    argv=["cat"],
                    cwd=project,
                    timeout=10,
                    output_cap=99,
                    stdin="piped",
                )
            )
        ]

    assert items[0] == "piped"
    assert isinstance(items[-1], ExecResult)


async def test_usage_round_trips_through_the_route(tmp_path: Path) -> None:
    transport = FakeTransport()
    transport.usage_samples = [
        UsageSample(job_id="vm", unit="core_second", quantity=12.0, watermark=3.0)
    ]
    async with _client(tmp_path, transport) as client:
        samples = await client.usage("job-1", workdir(tmp_path), final=True)

    assert samples == transport.usage_samples
    assert transport.usage_calls == [("job-1", workdir(tmp_path), True)]


async def test_a_host_swapped_while_idle_refuses_the_next_job(tmp_path: Path) -> None:
    """A host redeployed under another runtime between requests refuses the
    work itself, though the client saw no outage."""
    microvm = create_app(
        settings(tmp_path).model_copy(update={"runtime": "microvm"}),
        shell=ShellBackend(
            FakeTransport(live_on_spawn=True), RunnerConfig(local_runtime="microvm")
        ),
        runtime=ProcessRuntime(),
    )
    unsafe = create_app(settings(tmp_path), shell=backend(), runtime=ProcessRuntime())
    current = {"app": microvm}

    class Swappable(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            asgi = httpx.ASGITransport(app=current["app"])
            return await asgi.handle_async_request(request)

    client = ExecHostClient(
        "http://x", SECRET, transport=Swappable(), expected_runtime="microvm"
    )
    try:
        async with (
            microvm.router.lifespan_context(microvm),
            unsafe.router.lifespan_context(unsafe),
        ):
            await client.start()
            current["app"] = unsafe
            with pytest.raises(RuntimeUnavailableError, match="unsafe-process"):
                await client.create("job-1", JobCreate(workdir_path=workdir(tmp_path)))
            with pytest.raises(RuntimeUnavailableError):
                async for _ in client.stream(_TRUE_CALL):
                    pass
    finally:
        await client.stop()
