"""Transport that runs each job's wrapper as a named, detached microVM.

`MicroVMTransport` subclasses `ProcessTransport` for the host-side file
operations (`run`, `write_file`, `read_range`, `file_size`, `list_dir`,
`remove_tree`, `cancel_scheduler_jobs`). A run's control directory and
workdir are bind-mounted into the guest at their real host paths, so the
launcher process reads and writes them exactly as it would for a plain
process run. Only the lifecycle methods (`spawn_detached`, `is_alive`,
`terminate`, `release`, `start`, `stop`, `probe`) are overridden, resolving
a run to its named sandbox (`run-<job_id>`) through the microsandbox SDK
instead of a host pid. `start()` checks the host, boot-probes the guest
image and reconciles every sandbox this launcher already owns (a dead one
destroyed, an orphan missing its `run.sh` marker stopped and destroyed,
everything else reattached). `spawn_detached` boots the VM idle (`detached=True`,
no main command) and then daemonises the wrapper inside the guest
(`setsid bash run.sh </dev/null >/dev/null 2>&1 &`), the same shape as the local
`ProcessTransport` (`start_new_session=True` with closed stdio). A wrapper run
as the sandbox's own detached main command never executes, it dies before its
first line, so the pid file never appears; a booted-idle VM plus an in-guest
daemon is what the run needs. `release` tears down whatever is left once a run
has exited. An `asyncio.Lock` held from the busy-count
through sandbox creation keeps two concurrent `spawn_detached` calls from
both passing the `max_vms` cap and over-committing the host.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    HostPermissions,
    Image,
    MicrosandboxError,
    MountConfig,
    MountKind,
    Network,
    NetworkProfile,
    RootDisk,
    Sandbox,
    SandboxAlreadyExistsError,
    SandboxHandle,
    SandboxNotFoundError,
    SandboxStatus,
    SecurityProfile,
)

from snakedispatch import control
from snakedispatch.backend import LauncherBusyError, LaunchError
from snakedispatch.transports.process import ProcessTransport
from snakedispatch.vmhost import check_vm_host, kvm_available
from snakedispatch.vmimage import VmImageError, prepare_image

if TYPE_CHECKING:
    from snakedispatch.config import LauncherConfig
    from snakedispatch.vmimage import PreparedImage

logger = logging.getLogger(__name__)

# Sandbox labels, what a run-VM sandbox is (LABEL_KIND, always "run" for one
# of these), and the job/workdir it belongs to, read back by the reattach
# sweep in `start()`.
LABEL_KIND = "pypsa-app.kind"
LABEL_JOB = "pypsa-app.job"
LABEL_WORKDIR = "pypsa-app.workdir"
_KIND_RUN = "run"
_RUN_LABEL_FILTER = {LABEL_KIND: _KIND_RUN}

# The tag a loaded tarball image is given, so start() and every later create
# reference the same tag regardless of the tarball's own image name.
LOADED_TAG = "pypsa-app-runner:loaded"

GUEST_HOME = "/home/appuser"

# How long stop()/kill()/destroy() wait for the guest to shut down cleanly
# before the SDK gives up and forces it.
STOP_TIMEOUT = 30.0

_RUN_PREFIX = "run-"
_LIVE_STATUSES = (SandboxStatus.STARTING, SandboxStatus.RUNNING)

# The scratch that shadows `.pypsa-app` only has to hide a directory name.
# The control dir bind (the run's own subdirectory of it) needs real room for
# the console log and events file.
_APP_DIR_SHADOW_QUOTA_MIB = 16
_CONTROL_DIR_QUOTA_MIB = 4096
_GIT_DIR = ".git"


def sandbox_name(job_id: str) -> str:
    """The sandbox a job runs in. Fixed prefix so a listing can pick out runs."""
    return f"{_RUN_PREFIX}{job_id}"


def _shadow_root(job_id: str) -> Path:
    """Scratch that shadows this run's `.pypsa-app` mount inside the guest."""
    return Path(tempfile.gettempdir()) / "snakedispatch-shadow" / job_id


def _pixi_cache_dir(config: LauncherConfig) -> str:
    """`config.pixi_cache_dir`, guaranteed set. Required whenever a
    `MicroVMTransport` exists (`LauncherConfig` enforces it for
    `local_runtime == "microvm"`, the only runtime this transport serves).
    """
    if config.pixi_cache_dir is None:
        msg = "pixi_cache_dir is required for the microvm runtime"
        raise LaunchError(msg)
    return config.pixi_cache_dir


def run_volumes(
    workdir: str, job_id: str, config: LauncherConfig, shadow_root: Path
) -> dict[str, MountConfig]:
    """The run VM's mount table, guest path to host bind.

    `<workdir>` itself, the run's own control directory and the caches are
    read-write. The shadow over `.pypsa-app` hides the app-owned state
    directory from the guest (its own control dir is bound back in
    separately, read-write) and `.git` is read-only, so the guest can inspect
    history but never plant a hook the host-side git invocations would run.
    """
    ctl_dir = str(control.control_dir(workdir, job_id))
    volumes: dict[str, MountConfig] = {
        workdir: MountConfig(
            kind=MountKind.BIND,
            bind=workdir,
            quota_mib=config.workdir_quota_mib,
            host_permissions=HostPermissions.MIRROR,
        ),
        f"{workdir}/{control.APP_DIR}": MountConfig(
            kind=MountKind.BIND,
            bind=str(shadow_root / "app_dir"),
            quota_mib=_APP_DIR_SHADOW_QUOTA_MIB,
            noexec=True,
            nosuid=True,
            nodev=True,
            host_permissions=HostPermissions.MIRROR,
        ),
        ctl_dir: MountConfig(
            kind=MountKind.BIND,
            bind=ctl_dir,
            quota_mib=_CONTROL_DIR_QUOTA_MIB,
            host_permissions=HostPermissions.MIRROR,
        ),
        f"{workdir}/{_GIT_DIR}": MountConfig(
            kind=MountKind.BIND,
            bind=f"{workdir}/{_GIT_DIR}",
            readonly=True,
            noexec=True,
            nosuid=True,
            nodev=True,
            host_permissions=HostPermissions.MIRROR,
        ),
    }
    pixi_cache_dir = _pixi_cache_dir(config)
    volumes[pixi_cache_dir] = MountConfig(
        kind=MountKind.BIND,
        bind=pixi_cache_dir,
        quota_mib=config.cache_quota_mib,
        host_permissions=HostPermissions.MIRROR,
    )
    if config.cache_dir is not None:
        volumes[config.cache_dir] = MountConfig(
            kind=MountKind.BIND,
            bind=config.cache_dir,
            quota_mib=config.cache_quota_mib,
            host_permissions=HostPermissions.MIRROR,
        )
    if config.download_cache_dir is not None:
        volumes[f"{GUEST_HOME}/.cache"] = MountConfig(
            kind=MountKind.BIND,
            bind=config.download_cache_dir,
            quota_mib=config.cache_quota_mib,
            host_permissions=HostPermissions.MIRROR,
        )
    return volumes


def run_env(config: LauncherConfig) -> dict[str, str]:
    """The run VM's whole guest environment. Nothing is inherited from the
    launcher's own process.
    """
    return {
        "HOME": GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PIXI_CACHE_DIR": _pixi_cache_dir(config),
        "PYTHONUNBUFFERED": "1",
    }


def _make_run_bind_dirs(shadow_root: Path, config: LauncherConfig) -> None:
    """Create the host bind targets a run VM needs that are not guaranteed to
    exist yet: the `.pypsa-app` shadow scratch and, when set, the shared
    output-cache root (`cache_dir`).

    A microVM bind mount requires its host path to exist before the VM boots.
    The wrapper `mkdir -p`s the cache subdirs, but that runs inside the guest
    after boot -- too late for the mount, and under `unsafe-process` (no bind)
    it is the only thing that creates the tree. The pixi and download caches
    are operator-warmed host mounts, so they are left alone.
    """
    (shadow_root / "app_dir").mkdir(parents=True, exist_ok=True)
    if config.cache_dir is not None:
        Path(config.cache_dir).mkdir(parents=True, exist_ok=True)


class MicroVMTransport(ProcessTransport):
    """Runs each job in its own named, detached microVM.

    Host-side file operations are inherited from `ProcessTransport` as-is.
    A run's control directory and workdir are real host paths, bind-mounted
    into the guest unchanged. Only the lifecycle methods below resolve a run
    to its sandbox instead of a host pid.
    """

    def __init__(self, config: LauncherConfig) -> None:
        super().__init__()
        self._config = config
        self.image: PreparedImage | None = None
        # Held from the busy-count through sandbox creation (including the
        # stale-replace path), so two concurrent `spawn_detached` calls
        # cannot both pass the `max_vms` cap and over-commit the host.
        self._spawn_lock = asyncio.Lock()
        # Job ids `terminate` saw with no sandbox yet, a cancel that landed
        # before the run VM finished booting. `spawn_detached` checks this
        # after creating the sandbox so that cancel still wins even though
        # `terminate` found nothing to signal.
        self._cancelled_during_launch: set[str] = set()

    def _image_setting(self) -> str:
        if self._config.image is None:
            msg = "image is required for the microvm runtime"
            raise LaunchError(msg)
        return self._config.image

    def _started_image(self) -> PreparedImage:
        if self.image is None:
            msg = "the microVM transport has not been started"
            raise LaunchError(msg)
        return self.image

    async def start(self) -> None:
        """Check the host, resolve and boot-probe the guest image, then
        reconcile every sandbox this launcher already owns.

        Any failure (a bad host, an image that will not load or boot, or
        an error walking the existing sandboxes) propagates out of this
        call. `main.py`'s lifespan calls it before serving any request, so
        that propagation is the app's boot refusal.
        """
        check_vm_host()
        image_setting = self._image_setting()
        image = await prepare_image(image_setting, loaded_tag=LOADED_TAG)
        await self._boot_probe(image)
        digest = image.digest
        if digest is None:
            # `prepare_image` reports no digest for a registry ref not yet in
            # the local store (`Image` has no pull operation of its own). The
            # boot probe above just pulled it under the same policy, so it is
            # now.
            digest = (await Image.get(image.ref)).manifest_digest
        self.image = image
        self.image_digest = digest
        self.kvm_available = True
        await self._sweep()

    async def _boot_probe(self, image: PreparedImage) -> None:
        probe_name = f"run-boot-probe-{uuid4().hex[:12]}"
        try:
            probe = await Sandbox.create(
                probe_name,
                image=Image.oci(
                    image.ref, root_disk=RootDisk.managed(self._config.vm_rootfs_mib)
                ),
                cpus=1,
                memory=512,
                network=Network.none(),
                ephemeral=True,
                pull_policy=image.pull_policy,
            )
            try:
                await probe.exec("/bin/sh", ["-c", "true"])
            finally:
                await probe.destroy(force=True, timeout=STOP_TIMEOUT)
        except MicrosandboxError as e:
            msg = (
                f"sandbox image {self._config.image} could not be booted: "
                f"{type(e).__name__}"
            )
            raise VmImageError(msg) from e

    async def _sweep(self) -> None:
        """Reconcile every `run`-labelled sandbox against this run's control
        directory. A dead one is destroyed, an orphan missing its `run.sh`
        marker is stopped and destroyed, everything else is left running.
        """
        cursor: str | None = None
        while True:
            page = await Sandbox.list_with(cursor=cursor, labels=_RUN_LABEL_FILTER)
            for handle in page.sandboxes:
                await self._reconcile(handle)
            cursor = page.next_cursor
            if cursor is None:
                return

    def _job_and_workdir(self, handle: SandboxHandle) -> tuple[str, str]:
        cfg = handle.config()
        labels: dict[str, str] = cfg.get("labels") or {}
        job_id: str | None = labels.get(LABEL_JOB)
        workdir: str | None = labels.get(LABEL_WORKDIR)
        if job_id is None:
            job_id = handle.name.removeprefix(_RUN_PREFIX)
        if workdir is None:
            workdir = str(cfg["workdir"])
        return job_id, workdir

    async def _reconcile(self, handle: SandboxHandle) -> None:
        if handle.status not in _LIVE_STATUSES:
            await handle.destroy(force=True, timeout=STOP_TIMEOUT)
            return
        job_id, workdir = self._job_and_workdir(handle)
        marker = control.control_file(workdir, job_id, control.RUN_SCRIPT)
        if not Path(marker).is_file():  # noqa: ASYNC240 single cheap local-FS stat
            await handle.stop(timeout=STOP_TIMEOUT)
            await handle.destroy(force=True, timeout=STOP_TIMEOUT)
            return
        logger.info(
            "reattached run sandbox",
            extra={"job_id": job_id, "sandbox": handle.name},
        )

    async def stop(self) -> None:
        """A no-op. Detached sandboxes outlive the launcher by design."""

    async def probe(self) -> bool:
        return kvm_available()

    async def _count_live_run_sandboxes(self, *, exclude: str | None = None) -> int:
        """Live `run`-labelled sandboxes against the `max_vms` cap.

        `exclude` (this job's own sandbox name) is left out. An idempotent
        relaunch of an already-live sandbox must not count against the cap
        it is not actually consuming a new slot for.
        """
        count = 0
        cursor: str | None = None
        while True:
            page = await Sandbox.list_with(cursor=cursor, labels=_RUN_LABEL_FILTER)
            count += sum(
                1
                for h in page.sandboxes
                if h.status in _LIVE_STATUSES and h.name != exclude
            )
            cursor = page.next_cursor
            if cursor is None:
                return count

    async def _get_or_none(self, name: str) -> SandboxHandle | None:
        try:
            return await Sandbox.get(name)
        except SandboxNotFoundError:
            return None

    async def _create_sandbox(
        self,
        name: str,
        image: PreparedImage,
        job_id: str,
        workdir: str,
        max_duration: float | None,
        shadow_root: Path,
    ) -> Sandbox:
        """Boot the run's VM idle, no main command.

        The wrapper is launched afterwards by `_launch_wrapper`, not as the
        sandbox's main command: a detached main command dies before it runs
        (see this module's docstring), so the VM boots idle and stays up on
        its own init until the wrapper's exit is seen and `release` tears it
        down.
        """
        return await Sandbox.create(
            name,
            image=Image.oci(
                image.ref, root_disk=RootDisk.managed(self._config.vm_rootfs_mib)
            ),
            cpus=self._config.resolved_vm_cpus,
            memory=self._config.resolved_vm_memory_mib,
            detached=True,
            ephemeral=False,
            replace=False,
            user=f"{os.getuid()}:{os.getgid()}",
            security=SecurityProfile.RESTRICTED,
            workdir=workdir,
            network=Network.from_profiles(NetworkProfile.PUBLIC),
            env=run_env(self._config),
            volumes=run_volumes(workdir, job_id, self._config, shadow_root),
            labels={LABEL_KIND: _KIND_RUN, LABEL_JOB: job_id, LABEL_WORKDIR: workdir},
            max_duration=max_duration,
            idle_timeout=None,
            pull_policy=image.pull_policy,
        )

    async def _launch_wrapper(
        self, sandbox: Sandbox, script: str, workdir: str
    ) -> None:
        """Start the run's wrapper as a daemon inside the booted guest.

        `setsid` plus closed stdio detaches it from the exec session so
        `shell` returns at once while the wrapper keeps running and writes its
        own pid to the control-dir bind. This mirrors the local
        `ProcessTransport` (`start_new_session=True`, stdio to `DEVNULL`); the
        guest env and user are the sandbox's own, inherited from `create`.
        """
        start = f"setsid bash {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
        await sandbox.shell(start, cwd=workdir, timeout=STOP_TIMEOUT)

    async def _replace_stale_sandbox(
        self,
        name: str,
        image: PreparedImage,
        job_id: str,
        workdir: str,
        max_duration: float | None,
        shadow_root: Path,
    ) -> Sandbox | None:
        """Handle `SandboxAlreadyExistsError`. `None` for an idempotent
        relaunch of a still-live duplicate, otherwise the freshly created
        sandbox once the stale one is destroyed.
        """
        existing = await self._get_or_none(name)
        if existing is not None and existing.status in _LIVE_STATUSES:
            return None
        if existing is not None:
            await existing.destroy(force=True, timeout=STOP_TIMEOUT)
        try:
            return await self._create_sandbox(
                name, image, job_id, workdir, max_duration, shadow_root
            )
        except MicrosandboxError as e:
            logger.warning(
                "run sandbox failed to start",
                exc_info=True,
                extra={"job_id": job_id},
            )
            msg = "The run sandbox failed to start"
            raise LaunchError(msg) from e

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        image = self._started_image()
        name = sandbox_name(job_id)

        async with self._spawn_lock:
            # Clear any stale tombstone from an earlier attempt for this same
            # job id, so a fresh spawn is not immediately self-destructed by
            # a cancel that landed (and was handled) during a previous try.
            self._cancelled_during_launch.discard(job_id)

            live = await self._count_live_run_sandboxes(exclude=name)
            if live >= self._config.max_vms:
                # This attempt never reaches the post-create tombstone check
                # below, the one place that would otherwise consume it.
                self._cancelled_during_launch.discard(job_id)
                raise LauncherBusyError

            shadow_root = _shadow_root(job_id)
            await asyncio.to_thread(_make_run_bind_dirs, shadow_root, self._config)

            sandbox: Sandbox | None
            try:
                sandbox = await self._create_sandbox(
                    name, image, job_id, workdir, max_duration, shadow_root
                )
            except SandboxAlreadyExistsError:
                sandbox = await self._replace_stale_sandbox(
                    name, image, job_id, workdir, max_duration, shadow_root
                )
                if sandbox is None:
                    return
            except MicrosandboxError as e:
                # This attempt never reaches the post-create tombstone check
                # below, the one place that would otherwise consume it.
                self._cancelled_during_launch.discard(job_id)
                logger.warning(
                    "run sandbox failed to start",
                    exc_info=True,
                    extra={"job_id": job_id},
                )
                msg = "The run sandbox failed to start"
                raise LaunchError(msg) from e

            if job_id in self._cancelled_during_launch:
                # `terminate` found no sandbox yet while this one was still
                # booting and recorded the tombstone instead. The cancel
                # still wins: tear down the sandbox this call just created
                # before anything (the wrapper launch below) starts using it.
                self._cancelled_during_launch.discard(job_id)
                try:
                    await sandbox.destroy(force=True, timeout=STOP_TIMEOUT)
                except MicrosandboxError:
                    logger.warning(
                        "failed to destroy run sandbox after a cancel during launch",
                        exc_info=True,
                        extra={"job_id": job_id},
                    )
                msg = "The run was cancelled while its sandbox was starting"
                raise LaunchError(msg)

        # The VM is booted idle; daemonise the wrapper inside it. A failure
        # here leaves a booted VM with no run, so tear it down before raising,
        # or it would hold a `max_vms` slot until the next boot sweep.
        try:
            await self._launch_wrapper(sandbox, script, workdir)
        except MicrosandboxError as e:
            try:
                await sandbox.destroy(force=True, timeout=STOP_TIMEOUT)
            except MicrosandboxError:
                logger.warning(
                    "failed to destroy run sandbox after a failed wrapper launch",
                    exc_info=True,
                    extra={"job_id": job_id},
                )
            logger.warning(
                "run wrapper failed to launch",
                exc_info=True,
                extra={"job_id": job_id},
            )
            msg = "The run sandbox failed to start"
            raise LaunchError(msg) from e

        await sandbox.detach()

    async def is_alive(
        self,
        job_id: str,
        workdir: str,  # noqa: ARG002 unused, the sandbox name is this transport's handle
    ) -> bool:
        handle = await self._get_or_none(sandbox_name(job_id))
        return handle is not None and handle.status in _LIVE_STATUSES

    async def terminate(
        self,
        job_id: str,
        workdir: str,  # noqa: ARG002 unused, the sandbox name is this transport's handle
        *,
        force: bool = False,
    ) -> bool:
        handle = await self._get_or_none(sandbox_name(job_id))
        if handle is None:
            self._cancelled_during_launch.add(job_id)
            return False
        if force:
            await handle.kill(timeout=STOP_TIMEOUT)
        else:
            await handle.stop(timeout=STOP_TIMEOUT)
        return True

    async def release(
        self,
        job_id: str,
        workdir: str,  # noqa: ARG002 unused, the sandbox name is this transport's handle
    ) -> None:
        """Destroy the run's sandbox, if any, and drop its shadow scratch.

        Idempotent, a missing sandbox is not an error. A `MicrosandboxError`
        destroying it is logged and swallowed rather than raised. The next
        boot's sweep is the net that eventually cleans up a sandbox this
        could not.

        Every run reaches this eventually (`status` calls it once a run goes
        terminal, `delete` calls it directly), so it also doubles as the
        backstop that bounds `_cancelled_during_launch`: a tombstone a
        `spawn_detached` failure path did not already discard is cleared
        here instead of living forever.
        """
        self._cancelled_during_launch.discard(job_id)
        try:
            handle = await self._get_or_none(sandbox_name(job_id))
            if handle is not None:
                await handle.destroy(force=True, timeout=STOP_TIMEOUT)
        except MicrosandboxError:
            logger.warning(
                "failed to release run sandbox",
                exc_info=True,
                extra={"job_id": job_id},
            )
            return
        await asyncio.to_thread(
            shutil.rmtree, str(_shadow_root(job_id)), ignore_errors=True
        )
