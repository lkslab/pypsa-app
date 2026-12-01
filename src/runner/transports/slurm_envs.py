"""`RemoteEnvStore`: the cluster pixi envs, installed over a `SlurmSshTransport`."""

from __future__ import annotations

import asyncio
import io
import logging
import math
import shlex
import tarfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from runner.envstore import (
    DEADLINE_GRACE,
    DEFAULT_INSTALL_TIMEOUT,
    POLL_INTERVAL,
    EnvRef,
)
from runner.errors import EnvBusyError, EnvInstallError, NoLockfileError
from runner.pixi import (
    ENV_READY_FILE,
    PIXI_RELEASE_BASE,
    PIXI_VERSION,
    REASON_NO_LOCKFILE,
    EnvSnapshot,
    read_env,
)
from runner.transports.slurm_ssh import _FAILURE_TAIL, _SSH_MARGIN, _TIMEOUT_EXIT

if TYPE_CHECKING:
    from runner.transports.slurm_ssh import ProfileResources, SlurmSshTransport

__all__ = ["REASON_PIXI_BOOTSTRAP_FAILED", "RemoteEnvStore", "install_srun_args"]

logger = logging.getLogger(__name__)

REASON_PIXI_BOOTSTRAP_FAILED = (
    "pixi {version} could not be installed under the cluster account"
)

_BOOTSTRAP_TIMEOUT = 600.0
_KILL_AFTER = 30


def install_srun_args(resources: ProfileResources) -> list[str]:
    """The `srun` arguments of the environment install job."""
    args = ["--ntasks=1", "--cpus-per-task=2", "--time=60", "--job-name=pypsa-app-env"]
    if resources.partition:
        args.append(f"--partition={resources.partition}")
    if resources.account:
        args.append(f"--account={resources.account}")
    return args


def _env_tar(snap: EnvSnapshot) -> bytes:
    """The snapshot's files as one uncompressed tar, paths workdir-relative."""
    buffer = io.BytesIO()
    now = int(time.time())
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for file in snap.files:
            info = tarfile.TarInfo(file.name)
            info.size = len(file.data)
            info.mode = file.mode
            info.mtime = now
            info.type = tarfile.REGTYPE
            tar.addfile(info, io.BytesIO(file.data))
    return buffer.getvalue()


def _bootstrap_script(pixi: str, version: str, release_base: str) -> str:
    """The shell that makes `pixi` the pinned version, downloading it if not."""
    q_pixi = shlex.quote(pixi)
    base = shlex.quote(release_base.rstrip("/"))
    return f"""\
PIXI={q_pixi}
WANT_VERSION={shlex.quote(version)}
if [ "$("$PIXI" --version 2>/dev/null)" != "pixi $WANT_VERSION" ]; then
    case "$(uname -m)" in
        x86_64) PIXI_ARCH=x86_64 ;;
        aarch64|arm64) PIXI_ARCH=aarch64 ;;
        *) echo "unsupported machine type: $(uname -m)" >&2; exit 1 ;;
    esac
    PIXI_BIN_DIR=$(dirname "$PIXI")
    mkdir -p "$PIXI_BIN_DIR" || exit 1
    PIXI_TMP=$(mktemp -d "$PIXI_BIN_DIR/.pixi-download.XXXXXX") || exit 1
    if curl -fsSL -o "$PIXI_TMP/pixi.tar.gz" \\
            {base}/v"$WANT_VERSION"/pixi-"$PIXI_ARCH"-unknown-linux-musl.tar.gz \\
        && tar -xzf "$PIXI_TMP/pixi.tar.gz" -C "$PIXI_TMP" pixi \\
        && chmod 755 "$PIXI_TMP/pixi" \\
        && mv -f "$PIXI_TMP/pixi" "$PIXI"; then
        rm -rf "$PIXI_TMP"
    else
        rm -rf "$PIXI_TMP"
        exit 1
    fi
    [ "$("$PIXI" --version 2>/dev/null)" = "pixi $WANT_VERSION" ] || exit 1
fi
"""


class RemoteEnvStore:
    """The `envs/<hash>` layout under the remote root, one install per lock hash.

    A successful profile or pixi probe is remembered for the store's lifetime; a
    failed one is probed again on the next call.
    """

    def __init__(
        self,
        transport: SlurmSshTransport,
        *,
        pixi_cache_dir: str | None = None,
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
        pixi_version: str = PIXI_VERSION,
        release_base: str = PIXI_RELEASE_BASE,
    ) -> None:
        self._transport = transport
        self._pixi_cache_dir = pixi_cache_dir
        self._install_timeout = install_timeout
        self._pixi_version = pixi_version
        self._release_base = release_base
        self._resources: ProfileResources | None = None
        self._pixi_ready = False

    async def pixi_path(self) -> str:
        """Where the bootstrapped pixi lives on the cluster."""
        return f"{await self._transport.remote_root()}/.pixi/bin/pixi"

    async def _profile(self) -> ProfileResources:
        if self._resources is None:
            self._resources = await self._transport.resolve_profile()
        return self._resources

    async def _bootstrap_pixi(self) -> None:
        if self._pixi_ready:
            return
        msg = REASON_PIXI_BOOTSTRAP_FAILED.format(version=self._pixi_version)
        # An ssh failure or timeout raises `TransportError`, which is retried.
        result = await self._transport.session.run(
            _bootstrap_script(
                await self.pixi_path(), self._pixi_version, self._release_base
            ),
            check=False,
            timeout=_BOOTSTRAP_TIMEOUT,
        )
        if result.exit_status != 0:
            logger.warning("pixi bootstrap failed: %s", result.stderr.strip())
            raise EnvInstallError(msg)
        self._pixi_ready = True

    async def ensure_env(self, workdir: str) -> EnvRef:
        """The environment for `workdir`'s lock files, installed once per hash."""
        snap = await asyncio.to_thread(read_env, Path(workdir))
        if snap is None:
            raise NoLockfileError(REASON_NO_LOCKFILE)
        digest = snap.digest
        resources = await self._profile()
        await self._bootstrap_pixi()
        envs = f"{await self._transport.remote_root()}/envs"
        env_dir = f"{envs}/{digest}"
        ready = f"{env_dir}/{ENV_READY_FILE}"
        lock = f"{envs}/{digest}.lock"
        ref = EnvRef(hash=digest, manifest_path=f"{env_dir}/{snap.manifest}")

        if await self._transport.session.file_size(ready) is not None:
            return ref
        await self._transport.session.run(f"mkdir -p {shlex.quote(envs)}")
        limit = self._install_timeout + DEADLINE_GRACE
        token = uuid.uuid4().hex
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if await self._take_lock(lock, token):
                try:
                    if await self._transport.session.file_size(ready) is None:
                        await self._install(
                            snap, env_dir, ready, resources, (lock, token)
                        )
                finally:
                    await self._transport.session.run(
                        f"{_owns(lock, token)} && rm -rf {shlex.quote(lock)}",
                        check=False,
                    )
                return ref
            if await self._transport.session.file_size(ready) is not None:
                return ref
            held = await self._transport.remote_age(lock)
            if (
                held is not None
                and held > limit
                and await self._reclaim_stale(lock, limit, token)
            ):
                continue
            await asyncio.sleep(POLL_INTERVAL)
        msg = "another install of this environment did not finish in time"
        raise EnvBusyError(msg)

    async def _take_lock(self, lock: str, token: str) -> bool:
        """`mkdir` the lock directory and stamp it with `token`, false when held."""
        q_lock = shlex.quote(lock)
        result = await self._transport.session.run(
            f"mkdir {q_lock} 2>/dev/null && printf %s {shlex.quote(token)} "
            f"> {shlex.quote(lock + '/owner')}",
            check=False,
        )
        return result.exit_status == 0

    async def _reclaim_stale(self, lock: str, limit: float, token: str) -> bool:
        """Move a lock older than `limit` aside and delete it, `mv` taking it once."""
        q_lock = shlex.quote(lock)
        stale = shlex.quote(f"{lock}.stale.{token}")
        result = await self._transport.session.run(
            f"[ $(( $(date +%s) - $(stat -c %Y {q_lock}) )) -ge {math.ceil(limit)} ]"
            f" && mv {q_lock} {stale} && rm -rf {stale}",
            check=False,
        )
        return result.exit_status == 0

    async def _install(
        self,
        snap: EnvSnapshot,
        env_dir: str,
        ready: str,
        resources: ProfileResources,
        owner: tuple[str, str],
    ) -> None:
        try:
            await self._run_install(snap, env_dir, ready, resources, owner)
        except BaseException:
            # Only while the lock is still ours: after a reclaim the directory
            # belongs to the new owner's install.
            await asyncio.shield(
                self._transport.session.run(
                    f"{_owns(*owner)} && rm -rf {shlex.quote(env_dir)}", check=False
                )
            )
            raise

    async def _run_install(
        self,
        snap: EnvSnapshot,
        env_dir: str,
        ready: str,
        resources: ProfileResources,
        owner: tuple[str, str],
    ) -> None:
        if self._pixi_cache_dir is None:
            cache = f"{await self._transport.remote_root()}/.cache/pixi"
        elif self._pixi_cache_dir.startswith("~"):
            cache = f"{await self._transport.resolve_home()}{self._pixi_cache_dir[1:]}"
        else:
            cache = self._pixi_cache_dir
        q_env = shlex.quote(env_dir)
        archive = await asyncio.to_thread(_env_tar, snap)
        await self._transport.session.run(
            f"rm -rf {q_env} && mkdir -p {q_env} {shlex.quote(cache)}"
            f" && tar -xf - -C {q_env}",
            stdin=archive,
        )
        srun = " ".join(shlex.quote(a) for a in install_srun_args(resources))
        pixi = shlex.quote(await self.pixi_path())
        seconds = math.ceil(self._install_timeout)
        # `timeout` bounds the cluster side too: killing the local ssh alone
        # would leave `srun pixi install` running in the directory.
        result = await self._transport.session.run(
            f"cd {q_env} && timeout --kill-after={_KILL_AFTER} {seconds} "
            f"srun {srun} env PIXI_CACHE_DIR={shlex.quote(cache)} {pixi} "
            "install --locked",
            check=False,
            timeout=seconds + _KILL_AFTER + _SSH_MARGIN,
        )
        if result.exit_status == _TIMEOUT_EXIT:
            msg = (
                "pixi install --locked failed for the workflow environment "
                f"(timed out after {self._install_timeout} s)"
            )
            raise EnvInstallError(msg)
        if result.exit_status != 0:
            tail = (result.stderr + result.stdout)[-_FAILURE_TAIL:].strip()
            logger.warning(
                "pixi install failed: %s",
                tail,
                extra={"workdir": str(snap.workdir), "env_hash": snap.digest},
            )
            msg = (
                "pixi install --locked failed for the workflow environment "
                f"(exit {result.exit_status})"
            )
            raise EnvInstallError(msg)
        marked = await self._transport.session.run(
            f"{_owns(*owner)} && cat > {shlex.quote(ready)}",
            check=False,
            stdin=snap.digest.encode(),
        )
        if marked.exit_status != 0:
            msg = "the environment install lock was reclaimed by another install"
            raise EnvBusyError(msg)


def _owns(lock: str, token: str) -> str:
    """A shell test that is true while `token` still owns the `lock` directory."""
    owner = shlex.quote(f"{lock}/owner")
    return f'[ "$(cat {owner} 2>/dev/null)" = {shlex.quote(token)} ]'
