"""One shared pixi environment per lock hash, installed once under an `flock`."""

import asyncio
import contextlib
import fcntl
import logging
import shutil
import time
from pathlib import Path
from typing import IO, Protocol

from pydantic import BaseModel, ConfigDict

from runner.calls.call import Call, collect
from runner.calls.executor import Executor
from runner.errors import EnvBusyError, EnvInstallError, ExecutorError, NoLockfileError
from runner.pixi import (
    ENV_READY_FILE,
    LOCK_FILES,
    REASON_NO_LOCKFILE,
    PixiLayout,
    env_files,
    lock_hash,
)

logger = logging.getLogger(__name__)

DEFAULT_INSTALL_TIMEOUT = 1800
INSTALL_OUTPUT_CAP = 1_048_576
POLL_INTERVAL = 2.0
# Extra polling time past the install timeout.
DEADLINE_GRACE = 60
_FAILURE_TAIL = 2000


class EnvRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    hash: str
    manifest_path: str


class EnvSurface(Protocol):
    async def ensure_env(self, workdir: str) -> EnvRef: ...


class DisabledEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:  # noqa: ARG002 protocol arg
        msg = "Code execution is disabled on this instance."
        raise ExecutorError(msg)


def discard_project_env(workdir: Path) -> None:
    """Remove the project's own `.pixi` directory unless it is a symlink."""
    pixi_dir = workdir / ".pixi"
    if pixi_dir.is_symlink():
        logger.warning("not removing %s: it is a symlink", pixi_dir)
    elif pixi_dir.is_dir():
        _rmtree(pixi_dir)


def _refuse_symlinked_locks(workdir: Path) -> None:
    """Raise `EnvInstallError` when an env file is a symlink.

    A tool call can plant one through the workdir, and the host would then
    copy its target into the store every VM mounts.
    """
    for name in LOCK_FILES:
        if (workdir / name).is_symlink():
            msg = f"{name} in the workflow is a symlink; refusing to install from it"
            raise EnvInstallError(msg)
    env_files(workdir)  # refuses a symlink under a path dependency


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
        await asyncio.to_thread(_refuse_symlinked_locks, source)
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
            fd = await asyncio.to_thread(self._try_lock, lock)
            if fd is None:
                if await asyncio.to_thread(ready.exists):
                    return await finish()
                await asyncio.sleep(POLL_INTERVAL)
                continue
            try:
                # A previous holder may have finished already.
                if not await asyncio.to_thread(ready.exists):
                    await self._install(source, env_dir, ready, digest)
            finally:
                await asyncio.to_thread(self._unlock, fd)
            return await finish()
        msg = "another install of this environment did not finish in time"
        raise EnvBusyError(msg)

    @staticmethod
    def _try_lock(lock: Path) -> IO[str] | None:
        """Take the exclusive lock without blocking, `None` if held."""
        lock.parent.mkdir(parents=True, exist_ok=True)
        # A fresh open per attempt, since flock only conflicts across descriptions.
        handle = lock.open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return None
        except BaseException:
            handle.close()
            raise
        return handle

    @staticmethod
    def _unlock(handle: IO[str]) -> None:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            handle.close()

    async def _install(
        self, source: Path, env_dir: Path, ready: Path, digest: str
    ) -> None:
        try:
            await self._run_install(source, env_dir)
            await asyncio.to_thread(ready.write_text, digest)
        except BaseException:
            await asyncio.to_thread(_rmtree, env_dir)
            raise

    async def _run_install(self, source: Path, env_dir: Path) -> None:
        await asyncio.to_thread(self._prepare, source, env_dir)
        result = await collect(
            self._executor,
            Call(
                argv=[
                    "env",
                    f"PIXI_CACHE_DIR={self._layout.cache_dir}",
                    self._pixi_path,
                    "install",
                    "--locked",
                ],
                cwd=env_dir,
                timeout=self._install_timeout,
                output_cap=INSTALL_OUTPUT_CAP,
                job="install",
            ),
        )
        if result.exit_code != 0 or result.timed_out:
            how = (
                f"timed out after {self._install_timeout} s"
                if result.timed_out
                else f"exit {result.exit_code}"
            )
            tail = (result.stderr + result.stdout)[-_FAILURE_TAIL:]
            logger.warning(
                "pixi install failed: %s",
                tail,
                extra={"workdir": str(source), "env_hash": env_dir.name},
            )
            msg = f"pixi install --locked failed for the workflow environment ({how})"
            raise EnvInstallError(msg)

    @staticmethod
    def _prepare(source: Path, env_dir: Path) -> None:
        _rmtree(env_dir)
        env_dir.mkdir(parents=True)
        for name in env_files(source):
            (env_dir / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, env_dir / name)
