"""Shared fixtures-as-functions for the exec-host app tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from runner.backend import ShellBackend
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.pixi import PixiLayout
from tests.support.fakes.exec_host import (
    DEFAULT_AUTH,
    DEFAULT_SECRET,
    exec_host_settings,
)
from tests.support.fakes.transport import FakeTransport
from tests.support.pixi import write_fake_pixi

if TYPE_CHECKING:
    from pathlib import Path

    from runner.exechost.settings import ExecHostSettings

SECRET = DEFAULT_SECRET
AUTH = DEFAULT_AUTH


def settings(projects_root: Path) -> ExecHostSettings:
    return exec_host_settings(projects_root, secret=SECRET)


def workdir(root: Path) -> str:
    """A project directory under `root`, as a request sends it."""
    return str(root / "project")


def backend(transport: FakeTransport | None = None) -> ShellBackend:
    return ShellBackend(
        transport or FakeTransport(live_on_spawn=True),
        RunnerConfig(local_runtime="unsafe-process"),
    )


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
        FakeTransport(live_on_spawn=True),
        RunnerConfig(local_runtime="unsafe-process"),
        envs,
    )
