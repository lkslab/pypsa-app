"""The `/calls` routes over `ProcessRuntime` and a recording fake runtime."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from runner.errors import VmBusyError
from runner.exechost.app import ClientGoneError, _until_disconnect, create_app
from runner.exechost.wire import STREAM_NO_RESULT
from runner.pixi import ENV_READY_FILE
from tests.runner.exechost.helpers import (
    AUTH,
    backend,
    backend_with_envs,
    env_store,
    project_with_lock,
    settings,
)
from tests.support.fakes.exec_host import ExecutorRuntime, exec_host_http

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from runner.calls.call import ExecResult


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


def _body(cwd: Path | str, argv: list[str]) -> dict[str, Any]:
    return {"argv": argv, "cwd": str(cwd), "timeout": 10, "output_cap": 10_000}


async def test_stream_yields_lines_then_one_result(
    tmp_path: Path, project: Path
) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post(
            "/calls/stream", json=_body(project, ["printf", "a\\nb\\n"])
        )

    assert response.headers["content-type"].startswith("application/x-ndjson")
    items = [json.loads(line) for line in response.text.splitlines()]
    lines = [i["line"] for i in items if "line" in i]
    assert "".join(lines).replace("\n", "") == "ab"
    assert "result" in items[-1]
    assert sum("result" in i for i in items) == 1
    assert items[-1]["result"]["exit_code"] == 0


async def test_readonly_stream_is_403_workdir_readonly(
    tmp_path: Path, project: Path
) -> None:
    body = _body(project, ["true"]) | {"policy": {"workdir_readonly": True}}
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post("/calls/stream", json=body)

    assert response.status_code == 403
    assert response.json()["error"] == "WorkdirReadonlyError"


class _BusyExecutor:
    async def stream(
        self, *args: object, **kwargs: object
    ) -> AsyncGenerator[str | ExecResult]:
        raise VmBusyError("no slot")
        yield ""


class _HangingExecutor:
    """`stream` never yields, and records its own cancellation."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def stream(
        self, *args: object, **kwargs: object
    ) -> AsyncGenerator[str | ExecResult]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        yield ""


async def test_busy_stream_is_503(tmp_path: Path, project: Path) -> None:
    async with exec_host_http(
        runtime=ExecutorRuntime(_BusyExecutor()), projects_root=tmp_path
    ) as http:
        stream = await http.post("/calls/stream", json=_body(project, ["true"]))

    assert stream.status_code == 503
    assert stream.json() == {"error": "VmBusyError", "detail": "no slot"}


async def test_disconnect_cancels_the_stream_task(
    tmp_path: Path, project: Path
) -> None:
    executor = _HangingExecutor()
    app = create_app(
        settings(tmp_path), shell=backend(), runtime=ExecutorRuntime(executor)
    )
    payload = json.dumps(_body(project, ["true"])).encode()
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
        "path": "/calls/stream",
        "raw_path": b"/calls/stream",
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


class _StreamExecutor:
    """`stream` yields `items`, then ends without a result unless one is listed."""

    def __init__(self, *items: str | ExecResult) -> None:
        self._items = items

    async def stream(
        self, *args: object, **kwargs: object
    ) -> AsyncGenerator[str | ExecResult]:
        for item in self._items:
            yield item


async def test_stream_ending_before_any_item_is_503(
    tmp_path: Path, project: Path
) -> None:
    async with exec_host_http(
        runtime=ExecutorRuntime(_StreamExecutor()), projects_root=tmp_path
    ) as http:
        response = await http.post("/calls/stream", json=_body(project, ["true"]))

    assert response.status_code == 503
    assert response.json() == {
        "error": "TransportError",
        "detail": STREAM_NO_RESULT,
    }


async def test_stream_ending_after_a_line_has_a_trailing_error(
    tmp_path: Path,
    project: Path,
) -> None:
    async with exec_host_http(
        runtime=ExecutorRuntime(_StreamExecutor("a")), projects_root=tmp_path
    ) as http:
        response = await http.post("/calls/stream", json=_body(project, ["true"]))

    items = [json.loads(line) for line in response.text.splitlines()]
    assert items[0] == {"line": "a"}
    assert items[-1]["error"]["error"] == "TransportError"


async def test_mapped_server_error_is_logged_at_warning(
    tmp_path: Path, project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with exec_host_http(
        runtime=ExecutorRuntime(_BusyExecutor()), projects_root=tmp_path
    ) as http:
        with caplog.at_level(logging.WARNING, logger="runner.exechost.app"):
            await http.post("/calls/stream", json=_body(project, ["true"]))

    assert any(
        r.levelno == logging.WARNING and "VmBusyError" in r.getMessage()
        for r in caplog.records
    )


class _Gone:
    async def is_disconnected(self) -> bool:
        return True


async def test_teardown_failure_after_disconnect_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fails_on_cancel() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            msg = "teardown broke"
            raise RuntimeError(msg) from None

    with (
        caplog.at_level(logging.WARNING, logger="runner.exechost.app"),
        pytest.raises(ClientGoneError),
    ):
        await _until_disconnect(_Gone(), fails_on_cancel())  # type: ignore[arg-type]

    assert any("teardown" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("job", ["install", "run"])
async def test_install_and_run_job_classes_are_reserved_for_the_exec_host(
    job: str, tmp_path: Path, project: Path
) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post(
            "/calls/stream", json={**_body(project, ["echo", "hi"]), "job": job}
        )

    assert response.status_code == 400
    assert "reserved" in response.json()["detail"]


async def test_stream_feeds_stdin_to_the_command(tmp_path: Path, project: Path) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post(
            "/calls/stream", json={**_body(project, ["cat"]), "stdin": "piped"}
        )

    items = [json.loads(line) for line in response.text.splitlines()]
    assert items[0] == {"line": "piped"}
    assert items[-1]["result"]["exit_code"] == 0


async def test_ensure_env_installs_into_the_store(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store, layout = env_store(tmp_path)
    proj = project_with_lock(root)
    async with exec_host_http(backend_with_envs(store), projects_root=root) as http:
        response = await http.post("/envs/ensure", json={"workdir": str(proj)})

    ref = response.json()
    assert response.status_code == 200
    assert ref["manifest_path"] == f"{layout.envs_dir}/{ref['hash']}/pixi.toml"
    assert (Path(layout.envs_dir) / ref["hash"] / ENV_READY_FILE).is_file()


async def test_ensure_env_without_a_store_is_500(tmp_path: Path) -> None:
    proj = project_with_lock(tmp_path)
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post("/envs/ensure", json={"workdir": str(proj)})

    assert response.status_code == 500
    assert response.json()["error"] == "LaunchError"


async def test_failed_install_is_400_with_its_detail(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store, _ = env_store(tmp_path, install_exit_code=3)
    proj = project_with_lock(root)
    async with exec_host_http(backend_with_envs(store), projects_root=root) as http:
        response = await http.post("/envs/ensure", json={"workdir": str(proj)})

    assert response.status_code == 400
    assert response.json()["error"] == "EnvInstallError"
    assert "exit 3" in response.json()["detail"]


async def test_project_without_lock_is_400(tmp_path: Path, project: Path) -> None:
    store, _ = env_store(tmp_path)
    async with exec_host_http(backend_with_envs(store), projects_root=tmp_path) as http:
        response = await http.post("/envs/ensure", json={"workdir": str(project)})

    assert response.status_code == 400
    assert response.json()["error"] == "NoLockfileError"
