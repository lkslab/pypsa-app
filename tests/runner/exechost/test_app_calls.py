"""The `/calls` routes over `ProcessRuntime` and a recording fake runtime."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from runner.exechost.app import create_app
from runner.percall.executor import ExecResult, VmBusyError
from runner.percall.runtime import ProcessRuntime, Runtime, RuntimeHealth
from tests.runner.exechost.helpers import AUTH, backend, client, settings

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

    from runner.percall.executor import Executor


def _body(cwd: Path | str, argv: list[str]) -> dict[str, Any]:
    return {"argv": argv, "cwd": str(cwd), "timeout": 10, "output_cap": 10_000}


async def test_run_echoes_stdout(tmp_path: Path) -> None:
    async with client() as http:
        response = await http.post("/calls/run", json=_body(tmp_path, ["echo", "hi"]))

    assert response.status_code == 200
    assert response.json()["stdout"] == "hi\n"
    assert response.json()["exit_code"] == 0


async def test_stream_yields_lines_then_one_result(tmp_path: Path) -> None:
    async with client() as http:
        response = await http.post(
            "/calls/stream", json=_body(tmp_path, ["printf", "a\\nb\\n"])
        )

    assert response.headers["content-type"].startswith("application/x-ndjson")
    items = [json.loads(line) for line in response.text.splitlines()]
    lines = [i["line"] for i in items if "line" in i]
    assert "".join(lines).replace("\n", "") == "ab"
    assert "result" in items[-1]
    assert sum("result" in i for i in items) == 1
    assert items[-1]["result"]["exit_code"] == 0


async def test_write_text_under_readonly_policy_is_403(tmp_path: Path) -> None:
    async with client() as http:
        response = await http.post(
            "/calls/write-text",
            json={
                "path": "notes.txt",
                "content": "x",
                "cwd": str(tmp_path),
                "policy": {"workdir_readonly": True},
            },
        )

    assert response.status_code == 403
    assert response.json()["error"] == "WriteRefusedError"
    assert not (tmp_path / "notes.txt").exists()


async def test_write_text_writes_and_is_204(tmp_path: Path) -> None:
    async with client() as http:
        response = await http.post(
            "/calls/write-text",
            json={"path": "notes.txt", "content": "x", "cwd": str(tmp_path)},
        )

    assert response.status_code == 204
    assert (tmp_path / "notes.txt").read_text() == "x"


async def test_readonly_run_is_403_workdir_readonly(tmp_path: Path) -> None:
    body = _body(tmp_path, ["true"]) | {"policy": {"workdir_readonly": True}}
    async with client() as http:
        response = await http.post("/calls/run", json=body)

    assert response.status_code == 403
    assert response.json()["error"] == "WorkdirReadonlyError"


class _BusyExecutor:
    async def run(self, *args: object, **kwargs: object) -> ExecResult:
        raise VmBusyError("no slot")

    async def stream(
        self, *args: object, **kwargs: object
    ) -> AsyncGenerator[str | ExecResult]:
        raise VmBusyError("no slot")
        yield ""


class _HangingExecutor:
    """`run` never finishes, and records its own cancellation."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def run(self, *args: object, **kwargs: object) -> ExecResult:
        self.started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        raise AssertionError


class _FakeRuntime(ProcessRuntime):
    name: Runtime = "unsafe-process"

    def __init__(self, executor: object) -> None:
        self._executor = executor

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="unsafe-process")

    def executor(self) -> Executor:
        return self._executor  # type: ignore[return-value]


async def test_busy_run_and_stream_are_503(tmp_path: Path) -> None:
    async with client(runtime=_FakeRuntime(_BusyExecutor())) as http:
        run = await http.post("/calls/run", json=_body(tmp_path, ["true"]))
        stream = await http.post("/calls/stream", json=_body(tmp_path, ["true"]))

    assert run.status_code == 503
    assert run.json() == {"error": "VmBusyError", "detail": "no slot"}
    assert stream.status_code == 503
    assert stream.json()["error"] == "VmBusyError"


async def test_disconnect_cancels_the_run_task(tmp_path: Path) -> None:
    executor = _HangingExecutor()
    app = create_app(settings(), shell=backend(), runtime=_FakeRuntime(executor))
    payload = json.dumps(_body(tmp_path, ["true"])).encode()
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": payload, "more_body": False})
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return await inbox.get()

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/calls/run",
        "raw_path": b"/calls/run",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            (b"authorization", AUTH["Authorization"].encode()),
        ],
        "server": ("exec-host", 80),
        "client": ("test", 1),
    }
    async with app.router.lifespan_context(app):
        request = asyncio.create_task(app(scope, receive, send))
        await asyncio.wait_for(executor.started.wait(), 5)
        inbox.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(executor.cancelled.wait(), 5)
        await asyncio.wait_for(request, 5)

    assert executor.cancelled.is_set()
