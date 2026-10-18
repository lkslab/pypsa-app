"""One shared pixi environment per lock hash.

`EnvStore.ensure_env` installs the environment a workdir's lock describes
into `<envs_dir>/<hash>` once and returns where its manifest lives. Concurrent
callers coordinate through a `<hash>.lock` directory (`mkdir` is atomic on
every filesystem the store sits on): the winner writes an owner token into
it and installs, the others poll until the `ready` marker appears. A lock
older than the install timeout plus a grace is taken to be orphaned; a waiter
takes it over by renaming it to a unique tombstone, which only one waiter can
win. The holder only ever removes a lock that still carries its own token.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from runner.percall.errors import ExecutorError
from runner.percall.executor import Executor
from runner.pixi import (
    ENV_READY_FILE,
    LOCK_FILES,
    REASON_NO_LOCKFILE,
    PixiLayout,
    lock_hash,
)

logger = logging.getLogger(__name__)

DEFAULT_INSTALL_TIMEOUT = 1800
INSTALL_OUTPUT_CAP = 1_048_576
POLL_INTERVAL = 2.0
# how long past the install timeout a waiter keeps polling a live install
DEADLINE_GRACE = 60
_FAILURE_TAIL = 2000
OWNER_FILE = "owner"


class EnvRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    hash: str
    manifest_path: str


class EnvSurface(Protocol):
    async def ensure_env(self, workdir: str) -> EnvRef: ...


class NoLockfileError(ExecutorError):
    """The workdir has no `pixi.lock` to install from."""


class EnvInstallError(ExecutorError):
    """The environment could not be installed."""


class DisabledEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:  # noqa: ARG002 protocol arg
        msg = "Code execution is disabled on this instance."
        raise ExecutorError(msg)


def discard_project_env(workdir: Path) -> None:
    """Remove the project's own `.pixi` directory; a symlink is left alone."""
    pixi_dir = workdir / ".pixi"
    if pixi_dir.is_symlink():
        logger.warning("not removing %s: it is a symlink", pixi_dir)
    elif pixi_dir.is_dir():
        _rmtree(pixi_dir)


def _rmtree(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        shutil.rmtree(path)


class EnvStore:
    def __init__(
        self,
        layout: PixiLayout,
        executor: Executor,
        pixi_path: str = "pixi",
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
    ) -> None:
        self._layout = layout
        self._executor = executor
        self._pixi_path = pixi_path
        self._install_timeout = install_timeout

    async def ensure_env(self, workdir: str) -> EnvRef:
        source = Path(workdir)
        digest = await asyncio.to_thread(lock_hash, source)
        if digest is None:
            raise NoLockfileError(REASON_NO_LOCKFILE)
        envs = Path(self._layout.envs_dir)
        env_dir = envs / digest
        ready = env_dir / ENV_READY_FILE
        lock = envs / f"{digest}.lock"

        async def finish() -> EnvRef:
            await asyncio.to_thread(discard_project_env, source)
            manifest = env_dir / "pixi.toml"
            if not await asyncio.to_thread(manifest.is_file):
                manifest = env_dir / "pyproject.toml"
            return EnvRef(hash=digest, manifest_path=str(manifest))

        if await asyncio.to_thread(ready.exists):
            return await finish()

        deadline = time.monotonic() + self._install_timeout + DEADLINE_GRACE
        while time.monotonic() < deadline:
            try:
                token = await asyncio.to_thread(self._acquire, lock)
            except FileExistsError:
                if await asyncio.to_thread(ready.exists):
                    return await finish()
                if await asyncio.to_thread(self._is_stale, lock):
                    await asyncio.to_thread(self._take_over, lock, envs, digest)
                    continue
                await asyncio.sleep(POLL_INTERVAL)
                continue
            try:
                # another installer may have finished between our ready check
                # and winning the lock
                if not await asyncio.to_thread(ready.exists):
                    await self._install(source, env_dir, ready, digest, lock, token)
            finally:
                await asyncio.to_thread(self._release, lock, token)
            return await finish()
        msg = "another install of this environment did not finish in time"
        raise EnvInstallError(msg)

    @staticmethod
    def _acquire(lock: Path) -> str:
        lock.mkdir(parents=True)
        token = uuid.uuid4().hex
        (lock / OWNER_FILE).write_text(token)
        return token

    @staticmethod
    def _owns(lock: Path, token: str) -> bool:
        try:
            return (lock / OWNER_FILE).read_text() == token
        except OSError:
            return False

    def _release(self, lock: Path, token: str) -> None:
        if self._owns(lock, token):
            _rmtree(lock)

    def _stale_after(self) -> float:
        return self._install_timeout + DEADLINE_GRACE

    def _is_stale(self, lock: Path) -> bool:
        try:
            return time.time() - lock.stat().st_mtime > self._stale_after()
        except FileNotFoundError:
            return False

    def _take_over(self, lock: Path, envs: Path, digest: str) -> None:
        """Claim a stale lock by renaming it away; losers of the race return."""
        tombstone = envs / f"{digest}.lock.stale-{uuid.uuid4().hex}"
        try:
            lock.rename(tombstone)
        except OSError:
            return
        if not self._is_stale(tombstone):
            # a fresh lock appeared between the stale check and the rename
            try:
                tombstone.rename(lock)
            except OSError:
                _rmtree(tombstone)
            return
        _rmtree(tombstone)

    async def _install(
        self,
        source: Path,
        env_dir: Path,
        ready: Path,
        digest: str,
        lock: Path,
        token: str,
    ) -> None:
        try:
            await self._run_install(source, env_dir, lock, token)
            await asyncio.to_thread(ready.write_text, digest)
        except BaseException:
            if await asyncio.to_thread(self._owns, lock, token):
                await asyncio.to_thread(_rmtree, env_dir)
            raise

    async def _run_install(
        self, source: Path, env_dir: Path, lock: Path, token: str
    ) -> None:
        await asyncio.to_thread(self._prepare, source, env_dir)
        # the lock's age counts from here: executor boot and drain come on top
        # of the install timeout
        await asyncio.to_thread(os.utime, lock)
        result = await self._executor.run(
            [
                "env",
                f"PIXI_CACHE_DIR={self._layout.cache_dir}",
                self._pixi_path,
                "install",
                "--locked",
            ],
            env_dir,
            self._install_timeout,
            INSTALL_OUTPUT_CAP,
            job="install",
        )
        if not await asyncio.to_thread(self._owns, lock, token):
            msg = "lost the install lock of this environment before it finished"
            raise EnvInstallError(msg)
        if result.exit_code != 0 or result.timed_out:
            how = (
                f"timed out after {self._install_timeout} s"
                if result.timed_out
                else f"exit {result.exit_code}"
            )
            tail = (result.stderr + result.stdout)[-_FAILURE_TAIL:]
            msg = (
                "pixi install --locked failed for the workflow environment "
                f"({how}): {tail}"
            )
            raise EnvInstallError(msg)

    @staticmethod
    def _prepare(source: Path, env_dir: Path) -> None:
        _rmtree(env_dir)
        env_dir.mkdir(parents=True)
        for name in LOCK_FILES:
            if (source / name).is_file():
                shutil.copy2(source / name, env_dir / name)
