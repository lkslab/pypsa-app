"""Shared fixtures-as-functions for the exec-host app tests."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx

from runner import control
from runner.backend import ShellBackend
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import ProcessRuntime
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.exechost.app import create_app
from runner.pixi import PixiLayout
from tests.helpers.exec_host_asgi import exec_host_settings
from tests.runner.fakes import FakeTransport, write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from runner.calls.runtime import ExecRuntime
    from runner.exechost.settings import ExecHostSettings
    from runner.protocols import JobSurface

SECRET = "s3cret-s3cret-s3cret"
AUTH = {"Authorization": f"Bearer {SECRET}"}


class SpawningTransport(FakeTransport):
    """A fake whose spawned run writes its pid and heartbeat and is alive at once."""

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        await super().spawn_detached(
            script, job_id=job_id, workdir=workdir, max_duration=max_duration
        )
        pid_path = script.rsplit("/", 1)[0] + f"/{control.PID_FILE}"
        self.files[pid_path] = b"4242"
        self.touch(script.rsplit("/", 1)[0] + f"/{control.HEARTBEAT_FILE}")
        self.alive_jobs.add(job_id)


def settings(projects_root: Path) -> ExecHostSettings:
    return exec_host_settings(projects_root, secret=SECRET)


def workdir(root: Path) -> str:
    """A project directory under `root`, as a request sends it."""
    return str(root / "project")


def backend(transport: FakeTransport | None = None) -> ShellBackend:
    return ShellBackend(
        transport or SpawningTransport(), RunnerConfig(local_runtime="unsafe-process")
    )


@asynccontextmanager
async def client(
    shell: JobSurface | None = None,
    runtime: ExecRuntime | None = None,
    *,
    projects_root: Path,
    headers: dict[str, str] | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        settings(projects_root),
        shell=shell or backend(),
        runtime=runtime or ProcessRuntime(),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://exec-host",
            headers=AUTH if headers is None else headers,
        ) as http,
    ):
        yield http


def project_with_lock(root: Path, name: str = "project", lock: str = "lock-a") -> Path:
    """A project directory under `root` holding a pixi lock and manifest."""
    path = root / name
    path.mkdir(exist_ok=True)
    (path / "pixi.lock").write_text(lock)
    (path / "pixi.toml").write_text("[project]\nname='x'\n")
    return path


def env_store(
    base: Path, *, install_exit_code: int = 0, argv_log: Path | None = None
) -> tuple[EnvStore, PixiLayout]:
    """An `EnvStore` over the real `LocalExecutor` and a fake pixi under `base`."""
    tools = base / "tools"
    tools.mkdir(exist_ok=True)
    pixi = write_fake_pixi(
        tools, install_exit_code=install_exit_code, argv_log=argv_log
    )
    layout = PixiLayout.from_root(str(base / "pixi"))
    return EnvStore(layout, LocalExecutor("pixi", WorkdirLocks()), str(pixi)), layout


def backend_with_envs(envs: EnvStore) -> ShellBackend:
    return ShellBackend(
        SpawningTransport(), RunnerConfig(local_runtime="unsafe-process"), envs
    )
