"""`EnvStore.ensure_env`: one pixi env per lock hash, installed once."""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from typing import TYPE_CHECKING

import pytest

from runner import envstore
from runner.envstore import (
    DisabledEnvs,
    EnvInstallError,
    EnvStore,
    NoLockfileError,
)
from runner.percall.executor import ExecResult, ExecutorError, LocalExecutor
from runner.pixi import ENV_READY_FILE, REASON_NO_LOCKFILE, PixiLayout, lock_hash
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from pathlib import Path


class RecordingExecutor:
    """Records install calls and returns a configurable result."""

    def __init__(
        self,
        result: ExecResult | None = None,
        delay: float = 0.0,
        on_run=None,
    ) -> None:
        self.on_run = on_run
        self.calls: list[tuple[list[str], Path, str, int]] = []
        self.result = result or ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )
        self.delay = delay

    async def run(
        self,
        argv,
        cwd,
        timeout,  # noqa: ASYNC109
        output_cap,
        *,
        job="tool",
        **_kw,
    ) -> ExecResult:
        self.calls.append((argv, cwd, job, timeout))
        if self.on_run:
            self.on_run()
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.result


def _failed(**kw) -> ExecResult:
    base = {
        "stdout": "",
        "stderr": "",
        "exit_code": 1,
        "truncated": False,
        "timed_out": False,
    }
    return ExecResult(**{**base, **kw})


def _project(root: Path, name: str, lock: str = "lock-a") -> Path:
    d = root / name
    d.mkdir()
    (d / "pixi.lock").write_text(lock)
    (d / "pixi.toml").write_text("[project]\nname='x'\n")
    return d


@pytest.fixture
def layout(tmp_path: Path) -> PixiLayout:
    return PixiLayout.from_root(str(tmp_path / "pixi"))


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(envstore, "POLL_INTERVAL", 0.01)


async def test_same_lock_in_two_projects_installs_once(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    ex = RecordingExecutor()
    store = EnvStore(layout, ex)
    ref_a = await store.ensure_env(str(a))
    ref_b = await store.ensure_env(str(b))
    assert len(ex.calls) == 1
    assert ref_a == ref_b
    assert ref_a.hash == lock_hash(a)
    assert ref_a.manifest_path == f"{layout.envs_dir}/{ref_a.hash}/pixi.toml"
    assert ex.calls[0][2] == "install"


async def test_concurrent_calls_install_once(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    ex = RecordingExecutor(delay=0.1)
    store = EnvStore(layout, ex)
    ref_a, ref_b = await asyncio.gather(
        store.ensure_env(str(a)), store.ensure_env(str(b))
    )
    assert len(ex.calls) == 1
    assert ref_a == ref_b


async def test_pyproject_manifest_when_no_pixi_toml(
    tmp_path: Path, layout: PixiLayout
) -> None:
    d = tmp_path / "p"
    d.mkdir()
    (d / "pixi.lock").write_text("x")
    (d / "pyproject.toml").write_text("[project]\nname='x'\n")
    ref = await EnvStore(layout, RecordingExecutor()).ensure_env(str(d))
    assert ref.manifest_path.endswith(f"{ref.hash}/pyproject.toml")


async def test_stale_lock_is_taken_over(tmp_path: Path, layout: PixiLayout) -> None:
    a = _project(tmp_path, "a")
    lock = tmp_path / "pixi" / "envs" / f"{lock_hash(a)}.lock"
    lock.mkdir(parents=True)
    old = time.time() - 100
    os.utime(lock, (old, old))
    ex = RecordingExecutor()
    await EnvStore(layout, ex, install_timeout=10).ensure_env(str(a))
    assert len(ex.calls) == 1
    assert not lock.exists()


async def test_two_waiters_on_one_stale_lock_install_once(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    envs = tmp_path / "pixi" / "envs"
    lock = envs / f"{lock_hash(a)}.lock"
    lock.mkdir(parents=True)
    old = time.time() - 1000
    os.utime(lock, (old, old))
    ex = RecordingExecutor(delay=0.2)
    store = EnvStore(layout, ex, install_timeout=10)
    ref_a, ref_b = await asyncio.gather(
        store.ensure_env(str(a)), store.ensure_env(str(b))
    )
    assert len(ex.calls) == 1
    assert ref_a == ref_b
    assert sorted(p.name for p in envs.iterdir()) == [ref_a.hash]


async def test_holder_that_lost_its_lock_leaves_the_new_owner_alone(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    envs = tmp_path / "pixi" / "envs"
    lock = envs / f"{lock_hash(a)}.lock"

    def steal() -> None:
        shutil.rmtree(lock)
        lock.mkdir()
        (lock / "owner").write_text("someone-else")

    ex = RecordingExecutor(_failed(stderr="boom"), on_run=steal)
    with pytest.raises(EnvInstallError):
        await EnvStore(layout, ex).ensure_env(str(a))
    assert (lock / "owner").read_text() == "someone-else"
    assert (envs / lock_hash(a)).is_dir()


async def test_fresh_orphan_lock_blocks_until_deadline(
    tmp_path: Path, layout: PixiLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _project(tmp_path, "a")
    lock = tmp_path / "pixi" / "envs" / f"{lock_hash(a)}.lock"
    lock.mkdir(parents=True)
    future = time.time() + 1000  # never stale, so only the deadline ends the wait
    os.utime(lock, (future, future))
    ex = RecordingExecutor()
    monkeypatch.setattr(envstore, "DEADLINE_GRACE", 0)
    with pytest.raises(EnvInstallError, match="did not finish in time"):
        await EnvStore(layout, ex, install_timeout=1).ensure_env(str(a))
    assert ex.calls == []


async def test_cancelled_install_leaves_no_half_built_env(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    ex = RecordingExecutor(delay=5)
    task = asyncio.create_task(EnvStore(layout, ex).ensure_env(str(a)))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    envs = tmp_path / "pixi" / "envs"
    assert list(envs.iterdir()) == []


async def test_edited_manifest_installs_again(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    ex = RecordingExecutor()
    store = EnvStore(layout, ex)
    first = await store.ensure_env(str(a))
    (a / "pixi.toml").write_text("[project]\nname='y'\n")
    second = await store.ensure_env(str(a))
    assert first.hash != second.hash
    assert len(ex.calls) == 2


async def test_real_project_pixi_dir_is_removed(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    (a / ".pixi" / "envs").mkdir(parents=True)
    await EnvStore(layout, RecordingExecutor()).ensure_env(str(a))
    assert not (a / ".pixi").exists()


async def test_symlinked_project_pixi_dir_survives(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    target = tmp_path / "elsewhere"
    target.mkdir()
    (a / ".pixi").symlink_to(target)
    await EnvStore(layout, RecordingExecutor()).ensure_env(str(a))
    assert (a / ".pixi").is_symlink()
    assert target.is_dir()


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(_failed(stderr="boom-err", stdout="out-text"), id="exit"),
        pytest.param(_failed(stderr="boom-err", timed_out=True), id="timeout"),
    ],
)
async def test_failed_install_leaves_nothing(
    tmp_path: Path, layout: PixiLayout, result: ExecResult
) -> None:
    a = _project(tmp_path, "a")
    digest = lock_hash(a)
    with pytest.raises(EnvInstallError) as err:
        await EnvStore(layout, RecordingExecutor(result)).ensure_env(str(a))
    assert "boom-err" in err.value.detail
    assert "pixi install --locked failed" in err.value.detail
    envs = tmp_path / "pixi" / "envs"
    assert not (envs / digest).exists()
    assert not (envs / f"{digest}.lock").exists()


async def test_missing_lockfile_raises(tmp_path: Path, layout: PixiLayout) -> None:
    d = tmp_path / "empty"
    d.mkdir()
    ex = RecordingExecutor()
    with pytest.raises(NoLockfileError) as err:
        await EnvStore(layout, ex).ensure_env(str(d))
    assert err.value.detail == REASON_NO_LOCKFILE
    assert ex.calls == []


async def test_real_executor_runs_install_in_env_dir(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "argv.log"
    pixi = write_fake_pixi(bin_dir, argv_log=log)
    ref = await EnvStore(layout, LocalExecutor(), pixi_path=str(pixi)).ensure_env(
        str(a)
    )
    env_dir = tmp_path / "pixi" / "envs" / ref.hash
    lines = log.read_text().splitlines()
    assert "install --locked" in lines
    assert f"PIXI_CACHE_DIR={layout.cache_dir}" in lines
    assert f"INSTALL_PWD={env_dir.resolve()}" in lines
    assert (env_dir / "pixi.toml").is_file()
    assert (env_dir / ENV_READY_FILE).read_text() == ref.hash


async def test_disabled_envs_raises() -> None:
    with pytest.raises(ExecutorError, match="disabled"):
        await DisabledEnvs().ensure_env("/x")
