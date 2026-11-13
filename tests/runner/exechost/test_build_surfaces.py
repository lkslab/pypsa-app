"""`build_surfaces`: the exec host assembles the shell and runtime per runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

from runner.backend import ShellBackend
from runner.calls.runtime import ProcessRuntime
from runner.envstore import DisabledEnvs
from runner.exechost.app import build_surfaces, create_app
from runner.exechost.settings import ExecHostSettings
from runner.transports.process import ProcessTransport
from runner.vm import MicroVMRuntime, MicroVMTransport, VmCap, VmHost
from tests.support.fakes.sdk import install_fake_sdk

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

SECRET = "s3cret-s3cret-s3cret"


def _settings(
    runtime: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> ExecHostSettings:
    monkeypatch.setenv("EXEC_RUNTIME", runtime)
    return ExecHostSettings(secret=SECRET, projects_root=str(root), max_vms=3)


def test_microvm_builds_one_host_and_shares_its_cap_with_the_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/x/runner:1")
    monkeypatch.setenv("VM_PIXI_DIR", str(tmp_path / "pixi"))
    shell, runtime, host = build_surfaces(_settings("microvm", tmp_path, monkeypatch))

    assert isinstance(shell, ShellBackend)
    assert isinstance(runtime, MicroVMRuntime)
    transport = shell._transport
    assert isinstance(transport, MicroVMTransport)
    assert isinstance(host.cap, VmCap)
    assert isinstance(host, VmHost)
    assert transport._host is host
    assert runtime.host is host
    assert host.cap.max_vms == 3


async def test_one_boot_probe_per_lifespan_and_one_host_shared_by_shell_and_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk = install_fake_sdk(monkeypatch)
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/x/runner:1")
    monkeypatch.setenv("VM_PIXI_DIR", str(tmp_path / "pixi"))
    monkeypatch.setenv("VM_STORE_DIR", str(tmp_path / "store"))
    (tmp_path / "store").mkdir()
    (tmp_path / ".snakemake-cache").mkdir()
    settings = _settings("microvm", tmp_path, monkeypatch)
    app = create_app(settings)

    async with app.router.lifespan_context(app):
        [probe] = sdk.create_calls
        assert probe["name"].startswith("boot-probe-")
        assert app.state.runtime.host is app.state.shell._transport._host

    assert len(sdk.create_calls) == 1


def test_unsafe_process_builds_a_process_backend_and_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell, runtime, host = build_surfaces(
        _settings("unsafe-process", tmp_path, monkeypatch)
    )

    assert isinstance(shell, ShellBackend)
    assert isinstance(shell._transport, ProcessTransport)
    assert isinstance(runtime, ProcessRuntime)
    assert host is None


def test_disabled_builds_a_job_surface_and_no_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell, runtime, host = build_surfaces(_settings("disabled", tmp_path, monkeypatch))

    assert isinstance(shell, ShellBackend)
    assert isinstance(shell._envs, DisabledEnvs)
    assert runtime is None
    assert host is None


async def test_a_disabled_host_boots_answers_health_and_refuses_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    app = create_app(_settings("disabled", tmp_path, monkeypatch))
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://host") as http,
    ):
        health = await http.get("/health")
        refused = await http.post(
            "/calls/stream",
            json={
                "argv": ["echo"],
                "cwd": str(project),
                "timeout": 10,
                "output_cap": 100,
            },
            headers={"Authorization": f"Bearer {SECRET}"},
        )

    assert health.status_code == 200
    assert refused.status_code == 400
    assert refused.json()["detail"] == "tool calls are disabled on this exec host"


class _Recorder:
    """A host, shell or runtime double journaling start/stop into one list."""

    def __init__(self, name: str, log: list[str], fail_start: bool = False) -> None:  # noqa: FBT001, FBT002
        self.name = name
        self.log = log
        self.fail_start = fail_start

    async def start(self) -> None:
        self.log.append(f"{self.name}.start")
        if self.fail_start:
            msg = f"{self.name} refused"
            raise RuntimeError(msg)

    async def stop(self) -> None:
        self.log.append(f"{self.name}.stop")


def _lifespan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    log: list[str],
    *,
    fail: str | None = None,
    with_host: bool = True,
) -> AbstractAsyncContextManager[None]:
    parts = {
        n: _Recorder(n, log, fail_start=n == fail) for n in ("host", "shell", "runtime")
    }
    host = parts["host"] if with_host else None
    monkeypatch.setattr(
        "runner.exechost.app.build_surfaces",
        lambda settings: (parts["shell"], parts["runtime"], host),
    )
    app = create_app(_settings("unsafe-process", tmp_path, monkeypatch))
    return app.router.lifespan_context(app)


async def test_lifespan_starts_the_host_first_and_stops_it_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log: list[str] = []

    async with _lifespan(tmp_path, monkeypatch, log):
        assert log == ["host.start", "shell.start", "runtime.start"]

    assert log[3:] == ["runtime.stop", "shell.stop", "host.stop"]


async def test_a_host_that_will_not_start_stops_the_boot_before_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log: list[str] = []

    with pytest.raises(RuntimeError, match="host refused"):
        async with _lifespan(tmp_path, monkeypatch, log, fail="host"):
            pass

    assert log == ["host.start"]


@pytest.mark.parametrize(
    ("fail", "expected"),
    [
        ("shell", ["host.start", "shell.start", "host.stop"]),
        (
            "runtime",
            [
                "host.start",
                "shell.start",
                "runtime.start",
                "shell.stop",
                "host.stop",
            ],
        ),
    ],
)
async def test_a_surface_that_will_not_start_stops_the_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail: str,
    expected: list[str],
) -> None:
    log: list[str] = []

    with pytest.raises(RuntimeError, match=f"{fail} refused"):
        async with _lifespan(tmp_path, monkeypatch, log, fail=fail):
            pass

    assert log == expected


async def test_no_host_means_no_host_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log: list[str] = []

    async with _lifespan(tmp_path, monkeypatch, log, with_host=False):
        pass

    assert log == ["shell.start", "runtime.start", "runtime.stop", "shell.stop"]


async def test_a_supplied_shell_and_runtime_build_no_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _unexpected(settings: ExecHostSettings) -> None:
        raise AssertionError

    monkeypatch.setattr("runner.exechost.app.build_surfaces", _unexpected)
    log: list[str] = []
    app = create_app(
        _settings("unsafe-process", tmp_path, monkeypatch),
        shell=_Recorder("shell", log),  # type: ignore[arg-type]
        runtime=_Recorder("runtime", log),  # type: ignore[arg-type]
    )

    async with app.router.lifespan_context(app):
        pass

    assert log == ["shell.start", "runtime.start", "runtime.stop", "shell.stop"]
