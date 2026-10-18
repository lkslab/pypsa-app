"""One shared pixi environment per lock hash.

`EnvStore.ensure_env` installs the environment a workdir's lock describes
into `<envs_dir>/<hash>` once and returns where its manifest lives. Concurrent
callers coordinate through a `<hash>.lock` directory (`mkdir` is atomic on
every filesystem the store sits on): the winner installs, the others poll
until the `ready` marker appears. A lock older than the install timeout is
taken to be orphaned and is taken over.
"""

import asyncio
import logging
import shutil
import time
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
        shutil.rmtree(pixi_dir, ignore_errors=True)


def _rmtree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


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
                await asyncio.to_thread(lock.mkdir, parents=True)
            except FileExistsError:
                if await asyncio.to_thread(ready.exists):
                    return await finish()
                if await asyncio.to_thread(self._is_stale, lock):
                    await asyncio.to_thread(_rmtree, lock)
                    continue
                await asyncio.sleep(POLL_INTERVAL)
                continue
            try:
                # another installer may have finished between our ready check
                # and winning the lock
                if not await asyncio.to_thread(ready.exists):
                    await self._install(source, env_dir, ready, digest)
            finally:
                await asyncio.to_thread(_rmtree, lock)
            return await finish()
        msg = "another install of this environment did not finish in time"
        raise EnvInstallError(msg)

    def _is_stale(self, lock: Path) -> bool:
        try:
            return time.time() - lock.stat().st_mtime > self._install_timeout
        except FileNotFoundError:
            return False

    async def _install(
        self, source: Path, env_dir: Path, ready: Path, digest: str
    ) -> None:
        await asyncio.to_thread(self._prepare, source, env_dir)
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
        if result.exit_code != 0 or result.timed_out:
            await asyncio.to_thread(_rmtree, env_dir)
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
        await asyncio.to_thread(ready.write_text, digest)

    @staticmethod
    def _prepare(source: Path, env_dir: Path) -> None:
        shutil.rmtree(env_dir, ignore_errors=True)
        env_dir.mkdir(parents=True)
        for name in LOCK_FILES:
            if (source / name).is_file():
                shutil.copy2(source / name, env_dir / name)
