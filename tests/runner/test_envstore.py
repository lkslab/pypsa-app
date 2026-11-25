"""`EnvStore.ensure_env`: one pixi env per lock hash, installed once."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import stat
import sys
from typing import TYPE_CHECKING

import pytest

from runner import envstore
from runner.calls.call import ExecResult
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.envstore import DisabledEnvs, EnvStore
from runner.errors import EnvBusyError, EnvInstallError, ExecutorError, NoLockfileError
from runner.pixi import ENV_READY_FILE, REASON_NO_LOCKFILE, PixiLayout, lock_hash
from tests.support.fakes.executor import RecordingExecutor
from tests.support.pixi import write_fake_pixi
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from pathlib import Path


def _refused_locks(store: EnvStore, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record every lock attempt `store` found held, the sign a waiter is polling."""
    refused: list[Path] = []
    try_lock = store._try_lock

    def spy(lock: Path):
        handle = try_lock(lock)
        if handle is None:
            refused.append(lock)
        return handle

    monkeypatch.setattr(store, "_try_lock", spy)
    return refused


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
    assert ex.calls[0].job == "install"


async def test_path_dependency_lands_in_the_env_dir(
    tmp_path: Path, layout: PixiLayout
) -> None:
    d = _project(tmp_path, "a")
    (d / "pixi.toml").write_text(
        "[workspace]\nname = 'x'\n[pypi-dependencies]\nx = { path = 'vendor/x' }\n"
    )
    (d / "vendor" / "x" / "src").mkdir(parents=True)
    (d / "vendor" / "x" / "src" / "m.py").write_text("x = 1\n")

    ref = await EnvStore(layout, RecordingExecutor()).ensure_env(str(d))

    env_dir = tmp_path / "pixi" / "envs" / ref.hash
    assert (env_dir / "vendor" / "x" / "src" / "m.py").read_text() == "x = 1\n"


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


@pytest.mark.parametrize("name", ["pixi.lock", "pixi.toml", "pyproject.toml"])
async def test_symlinked_lock_file_is_refused(
    tmp_path: Path, layout: PixiLayout, name: str
) -> None:
    d = _project(tmp_path, "a")
    target = tmp_path / "secret"
    target.write_text("[project]\nname='leak'\n")
    (d / name).unlink(missing_ok=True)
    (d / name).symlink_to(target)
    ex = RecordingExecutor()

    with pytest.raises(EnvInstallError, match=f"{name}.*symlink"):
        await EnvStore(layout, ex).ensure_env(str(d))

    assert ex.calls == []
    assert not (tmp_path / "pixi" / "envs").exists()


def _lock_path(tmp_path: Path, project: Path) -> Path:
    return tmp_path / "pixi" / "envs" / f"{lock_hash(project)}.lock"


async def test_leftover_lock_file_without_holder_does_not_block(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    lock = _lock_path(tmp_path, a)
    lock.parent.mkdir(parents=True)
    lock.write_text("")
    ex = RecordingExecutor()
    await EnvStore(layout, ex, install_timeout=10).ensure_env(str(a))
    assert len(ex.calls) == 1


async def test_lock_held_by_another_fd_blocks_until_deadline(
    tmp_path: Path, layout: PixiLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _project(tmp_path, "a")
    lock = _lock_path(tmp_path, a)
    lock.parent.mkdir(parents=True)
    ex = RecordingExecutor()
    monkeypatch.setattr(envstore, "DEADLINE_GRACE", 0)
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(EnvBusyError, match="did not finish in time"):
            await EnvStore(layout, ex, install_timeout=1).ensure_env(str(a))
    assert ex.calls == []


async def test_waiter_returns_when_holder_finishes_the_env(
    tmp_path: Path, layout: PixiLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _project(tmp_path, "a")
    lock = _lock_path(tmp_path, a)
    lock.parent.mkdir(parents=True)
    env_dir = lock.parent / lock_hash(a)
    ex = RecordingExecutor()
    store = EnvStore(layout, ex)
    refused = _refused_locks(store, monkeypatch)
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        task = asyncio.create_task(store.ensure_env(str(a)))
        await async_wait_for(lambda: refused or None, timeout=5.0, interval=0.01)
        assert not task.done()
        env_dir.mkdir()
        (env_dir / "pixi.toml").write_text("")
        (env_dir / ENV_READY_FILE).write_text("x")
    ref = await task
    assert ref.hash == lock_hash(a)
    assert ex.calls == []


async def test_crashed_holder_process_does_not_block_the_hash(
    tmp_path: Path, layout: PixiLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _project(tmp_path, "a")
    lock = _lock_path(tmp_path, a)
    lock.parent.mkdir(parents=True)
    code = (
        "import fcntl, sys, time\n"
        "f = open(sys.argv[1], 'a')\n"
        "fcntl.flock(f, fcntl.LOCK_EX)\n"
        "print('locked', flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, str(lock), stdout=asyncio.subprocess.PIPE
    )
    try:
        assert proc.stdout is not None
        assert (await proc.stdout.readline()).strip() == b"locked"
        ex = RecordingExecutor()
        store = EnvStore(layout, ex)
        refused = _refused_locks(store, monkeypatch)
        task = asyncio.create_task(store.ensure_env(str(a)))
        await async_wait_for(lambda: refused or None, timeout=5.0, interval=0.01)
        assert not task.done()
        assert ex.calls == []
        proc.kill()
        await proc.wait()
        await asyncio.wait_for(task, timeout=5)
    finally:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
    assert len(ex.calls) == 1


async def test_lock_rewritten_mid_install_does_not_change_what_is_installed(
    tmp_path: Path, layout: PixiLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = _project(tmp_path, "a")
    digest = lock_hash(a)
    store = EnvStore(layout, RecordingExecutor())
    try_lock = store._try_lock
    calls = 0

    def rewriting(lock: Path):
        nonlocal calls
        calls += 1
        if calls == 1:
            (a / "pixi.lock").write_text("rewritten")
        return try_lock(lock)

    monkeypatch.setattr(store, "_try_lock", rewriting)
    ref = await store.ensure_env(str(a))
    env_dir = tmp_path / "pixi" / "envs" / digest
    assert ref.hash == digest
    assert (env_dir / "pixi.lock").read_text() == "lock-a"
    assert (env_dir / ENV_READY_FILE).read_text() == digest


async def test_cancelled_install_leaves_no_half_built_env(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    ex = RecordingExecutor(delay=5)
    task = asyncio.create_task(EnvStore(layout, ex).ensure_env(str(a)))
    await async_wait_for(lambda: ex.calls or None, timeout=5.0, interval=0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    envs = tmp_path / "pixi" / "envs"
    assert not (envs / lock_hash(a)).exists()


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
    tmp_path: Path,
    layout: PixiLayout,
    result: ExecResult,
    caplog: pytest.LogCaptureFixture,
) -> None:
    a = _project(tmp_path, "a")
    digest = lock_hash(a)
    with caplog.at_level("WARNING"), pytest.raises(EnvInstallError) as err:
        await EnvStore(layout, RecordingExecutor(result=result)).ensure_env(str(a))
    assert "boom-err" not in err.value.detail
    assert "\n" not in err.value.detail
    assert err.value.detail.startswith("pixi install --locked failed")
    assert "boom-err" in caplog.text
    envs = tmp_path / "pixi" / "envs"
    assert not (envs / digest).exists()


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
    ref = await EnvStore(
        layout, LocalExecutor("pixi", WorkdirLocks()), pixi_path=str(pixi)
    ).ensure_env(str(a))
    env_dir = tmp_path / "pixi" / "envs" / ref.hash
    lines = log.read_text().splitlines()
    assert "install --locked" in lines
    assert f"PIXI_CACHE_DIR={layout.cache_dir}" in lines
    assert f"INSTALL_PWD={env_dir.resolve()}" in lines
    assert (env_dir / "pixi.toml").is_file()
    assert (env_dir / ENV_READY_FILE).read_text() == ref.hash


async def test_path_dependency_tree_lands_in_the_env_dir(
    tmp_path: Path, layout: PixiLayout
) -> None:
    a = _project(tmp_path, "a")
    (a / "pixi.toml").write_text(
        '[project]\nname="x"\n[pypi-dependencies]\nx = { path = "vendor/x" }\n'
    )
    (a / "vendor" / "x" / "src").mkdir(parents=True)
    (a / "vendor" / "x" / "src" / "x.py").write_text("a = 1\n")
    ref = await EnvStore(layout, RecordingExecutor()).ensure_env(str(a))
    env_dir = tmp_path / "pixi" / "envs" / ref.hash
    assert (env_dir / "vendor" / "x" / "src" / "x.py").read_text() == "a = 1\n"


def _dep_project(root: Path, manifest: str) -> Path:
    """A workdir whose manifest names `vendor/x`, a tree with a nested dir and a wheel."""
    d = root / "dep"
    d.mkdir()
    (d / "pixi.lock").write_bytes(b"lock\r\n\xe9")
    prefix = "tool.pixi." if manifest == "pyproject.toml" else ""
    (d / manifest).write_text(
        f'[project]\nname="x"\n[{prefix}pypi-dependencies]\n'
        'x = { path = "vendor/x" }\ny = { path = "vendor/y.whl" }\n'
    )
    (d / "vendor" / "x" / "src").mkdir(parents=True)
    (d / "vendor" / "x" / "src" / "x.py").write_bytes(b"a = 1\n")
    script = d / "vendor" / "x" / "run.sh"
    script.write_bytes(b"#!/bin/sh\n")
    script.chmod(0o755)
    (d / "vendor" / "y.whl").write_bytes(b"\x00wheel\xff")
    return d


@pytest.mark.parametrize("manifest", ["pixi.toml", "pyproject.toml"])
async def test_env_dir_holds_exactly_the_env_files_under_the_lock_hash(
    tmp_path: Path, layout: PixiLayout, manifest: str
) -> None:
    src = _dep_project(tmp_path, manifest)
    expected = lock_hash(src)

    ref = await EnvStore(layout, RecordingExecutor()).ensure_env(str(src))

    env_dir = tmp_path / "pixi" / "envs" / expected
    assert ref.hash == expected
    assert (env_dir / ENV_READY_FILE).read_text() == expected
    assert ref.manifest_path == str(env_dir / manifest)
    shipped = {
        p.relative_to(env_dir).as_posix()
        for p in env_dir.rglob("*")
        if p.is_file() and p.name != ENV_READY_FILE
    }
    assert shipped == {
        "pixi.lock",
        manifest,
        "vendor/x/src/x.py",
        "vendor/x/run.sh",
        "vendor/y.whl",
    }
    for name in shipped:
        assert (env_dir / name).read_bytes() == (src / name).read_bytes()
    run_sh = stat.S_IMODE((env_dir / "vendor" / "x" / "run.sh").stat().st_mode)
    assert run_sh == 0o755


async def test_disabled_envs_raises() -> None:
    with pytest.raises(ExecutorError, match="disabled"):
        await DisabledEnvs().ensure_env("/x")
