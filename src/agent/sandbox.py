"""The microVM runtime: `ExecRuntime` and `Executor` over the microsandbox SDK.

The only module in the agent service allowed to import `microsandbox` (the
`sandbox` extra). One ephemeral libkrun microVM per tool call: the workdir is
bind-mounted at its real host path so file paths round-trip unchanged, and a
throwaway empty directory is bind-mounted over `<workdir>/.pypsa-app` to hide
the app-owned state directory -- the guest sees it empty and writable, its
writes land in the throwaway scratch, and the scratch is discarded after the
call so the real app state is never exposed or touched. (A tmpfs would keep
those writes off the host disk entirely, but the SDK mounts one root-owned,
leaving the non-root guest unable to write into its own shadow.) `<workdir>/.git`
is bind-mounted read-only: the api process runs git in that same checkout
later, so the guest must never be able to plant hooks or config there. Network
is disabled, the guest uid mirrors the host process, and admission is capped
globally and per user through `agent.admission.SandboxAdmission`.
"""

import asyncio
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    ExecEventType,
    ExecHandle,
    ExecTimeoutError,
    Image,
    MicrosandboxError,
    MountConfig,
    MountKind,
    Network,
    PullPolicy,
    RootDisk,
    Sandbox,
    SecurityProfile,
)

from agent.admission import SandboxAdmission
from agent.executor import ExecResult, SandboxStartError, decode_capped, workdir_lock
from agent.runtime import Runtime, RuntimeHealth, RuntimeUnavailableError
from snakedispatch.control import APP_DIR
from snakedispatch.vmhost import VmHostError, check_vm_host
from snakedispatch.vmimage import VmImageError, prepare_image

if TYPE_CHECKING:
    from agent.settings import AgentSettings

logger = logging.getLogger(__name__)

# The tag a loaded tarball is given so start() and every call use the same
# reference regardless of what the tarball's own image name is.
_LOADED_TAG = "pypsa-app-sandbox:loaded"

# The tool-call sandbox's whole guest environment; nothing is inherited from
# the agent process.
_SANDBOX_ENV = {
    "HOME": "/tmp",  # noqa: S108 guest-side path, not a host tempfile
    "LANG": "C.UTF-8",
    "PYTHONUNBUFFERED": "1",
    "MPLBACKEND": "Agg",
}

# Write quota for the throwaway scratch that shadows the app-owned state
# directory. Small: it only needs to shadow a directory name, never hold real
# content.
_APP_DIR_SHADOW_QUOTA_MIB = 16

# Host-side name of the workflow checkout's git directory.
_GIT_DIR = ".git"


def _volumes(
    cwd: Path, shadow_root: Path, workdir_quota_mib: int
) -> dict[str, MountConfig]:
    """The guest's mount table for one call, creating the scratch dirs it binds.

    The workdir is mounted at its real path. `.pypsa-app` is shadowed by an
    empty writable scratch under `shadow_root`. `.git` is the real directory
    mounted read-only, so the model can inspect history but never write
    `core.hooksPath`, `core.fsmonitor` or a hook that the api process would
    then execute when it runs git in this checkout (`services/workdir_git.py`,
    same uid, so git's ownership check would not trip). A workdir with no
    checkout yet gets an empty read-only shadow instead, so the guest cannot
    pre-plant a `.git` for the later clone to inherit.
    """
    app_dir_shadow = shadow_root / "app_dir"
    app_dir_shadow.mkdir()
    git_dir = cwd / _GIT_DIR
    if not git_dir.is_dir():
        git_dir = shadow_root / "git"
        git_dir.mkdir()
    return {
        str(cwd): MountConfig(
            kind=MountKind.BIND,
            bind=str(cwd),
            quota_mib=workdir_quota_mib,
        ),
        str(cwd / APP_DIR): MountConfig(
            kind=MountKind.BIND,
            bind=str(app_dir_shadow),
            quota_mib=_APP_DIR_SHADOW_QUOTA_MIB,
            noexec=True,
            nosuid=True,
            nodev=True,
        ),
        str(cwd / _GIT_DIR): MountConfig(
            kind=MountKind.BIND,
            bind=str(git_dir),
            readonly=True,
            noexec=True,
            nosuid=True,
            nodev=True,
        ),
    }


class MicroVMRuntime:
    """The `microvm` runtime: KVM/kernel/image checks, health, executor factory."""

    name: Runtime = "microvm"
    exec_allowed = True

    def __init__(self, settings: "AgentSettings") -> None:
        self.settings = settings
        self.image_ref = ""
        self.image_digest: str | None = None
        self.pull_policy: PullPolicy = PullPolicy.IF_MISSING
        self.admission = SandboxAdmission(
            settings.sandbox_max_vms,
            settings.sandbox_max_vms_per_user,
            settings.sandbox_admission_wait,
        )

    async def start(self) -> None:
        """Validate the host, resolve the sandbox image, then boot-probe it.

        Host and image resolution failures (`VmHostError`/`VmImageError`,
        from the shared `snakedispatch.vmhost`/`vmimage` helpers) translate to
        `RuntimeUnavailableError` so app boot (which surfaces this message)
        tells the operator exactly what to fix; the boot probe's own failure
        keeps its own message.
        """
        try:
            check_vm_host()
        except VmHostError as e:
            raise RuntimeUnavailableError(str(e)) from e

        image_setting = self.settings.sandbox_image
        if image_setting is None:
            # AgentSettings already enforces this at construction when
            # exec_runtime == "microvm"; reaching here would be a config bug.
            msg = "AGENT_SANDBOX_IMAGE is required when AGENT_EXEC_RUNTIME=microvm"
            raise RuntimeUnavailableError(msg)

        try:
            prepared = await prepare_image(image_setting, loaded_tag=_LOADED_TAG)
        except VmImageError as e:
            raise RuntimeUnavailableError(str(e)) from e

        self.image_ref = prepared.ref
        self.pull_policy = prepared.pull_policy
        self.image_digest = prepared.digest

        try:
            probe = await Sandbox.create(
                name=f"tool-boot-probe-{uuid4().hex[:12]}",
                image=Image.oci(
                    self.image_ref,
                    root_disk=RootDisk.managed(self.settings.sandbox_rootfs_mib),
                ),
                cpus=self.settings.sandbox_cpus,
                memory=self.settings.sandbox_memory_mib,
                network=Network.none(),
                ephemeral=True,
                pull_policy=self.pull_policy,
            )
            try:
                await probe.exec("/bin/sh", ["-c", "true"])
            finally:
                await probe.destroy(force=True)
            if self.image_digest is None:
                # prepare_image couldn't report a digest for a registry ref
                # that wasn't yet local (see vmimage.prepare_image); the probe
                # above just pulled it, so it is now.
                self.image_digest = (await Image.get(self.image_ref)).manifest_digest
        except MicrosandboxError as e:
            msg = (
                f"sandbox image {self.image_ref} could not be loaded or "
                f"booted: {type(e).__name__}"
            )
            raise RuntimeUnavailableError(msg) from e

    async def stop(self) -> None:
        # Every sandbox is ephemeral and self-destroys at the end of the call
        # that created it (MicroVMExecutor.run's finally); nothing to release.
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            runtime="microvm", image_digest=self.image_digest, kvm_available=True
        )

    def executor_for(self, user_id: str) -> "MicroVMExecutor":
        return MicroVMExecutor(self, user_id)


async def _drain_events(
    handle: ExecHandle, output_cap: int, stdout_buf: bytearray, stderr_buf: bytearray
) -> int:
    """Consume one exec's event stream into the caller's buffers.

    Returns the process's exit code, or -1 once it reports FAILED (mirroring
    a shell's convention for a signal-killed command).
    """
    async for event in handle:
        if event.event_type == ExecEventType.STDOUT:
            if event.data and len(stdout_buf) <= output_cap:
                stdout_buf.extend(event.data)
        elif event.event_type == ExecEventType.STDERR:
            if event.data and len(stderr_buf) <= output_cap:
                stderr_buf.extend(event.data)
        elif event.event_type == ExecEventType.EXITED:
            return event.code if event.code is not None else -1
        elif event.event_type == ExecEventType.FAILED:
            if event.data:
                stderr_buf.extend(event.data)
            return -1
    return -1


class MicroVMExecutor:
    """One ephemeral libkrun microVM per `run` call, scoped to one user."""

    def __init__(self, runtime: MicroVMRuntime, user_id: str) -> None:
        self._runtime = runtime
        self._user_id = user_id

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
    ) -> ExecResult:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        # Workdir lock first: a call queued behind another on the same project
        # must not hold a VM slot while nothing of its own is running.
        async with (
            workdir_lock(resolved_cwd),
            self._runtime.admission.slot(self._user_id),
        ):
            return await self._run_locked(argv, resolved_cwd, timeout, output_cap)

    async def _run_locked(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
    ) -> ExecResult:
        runtime = self._runtime
        settings = runtime.settings
        sandbox_name = f"tool-{uuid4().hex[:12]}"
        sandbox: Sandbox | None = None
        handle: ExecHandle | None = None
        shadow_root: Path | None = None
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        exit_code = -1
        timed_out = False

        try:
            # Host-uid-owned scratch holding the empty dirs `_volumes` binds
            # over `.pypsa-app` (and `.git` when there is no checkout yet);
            # discarded in the finally so nothing survives the call.
            shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
            volumes = _volumes(cwd, shadow_root, settings.sandbox_workdir_quota_mib)
            try:
                sandbox = await Sandbox.create(
                    name=sandbox_name,
                    image=Image.oci(
                        runtime.image_ref,
                        root_disk=RootDisk.managed(settings.sandbox_rootfs_mib),
                    ),
                    cpus=settings.sandbox_cpus,
                    memory=settings.sandbox_memory_mib,
                    security=SecurityProfile.RESTRICTED,
                    user=f"{os.getuid()}:{os.getgid()}",
                    network=Network.none(),
                    workdir=str(cwd),
                    env=_SANDBOX_ENV,
                    volumes=volumes,
                    ephemeral=True,
                    max_duration=timeout + 30,
                    pull_policy=runtime.pull_policy,
                )
            except MicrosandboxError:
                logger.warning(
                    "sandbox failed to start",
                    exc_info=True,
                    extra={"sandbox": sandbox_name},
                )
                msg = "The sandbox failed to start"
                raise SandboxStartError(msg) from None

            try:
                handle = await sandbox.exec_stream(
                    argv[0], argv[1:], cwd=str(cwd), timeout=timeout
                )
            except MicrosandboxError as e:
                # The sandbox itself booted; only the exec inside it failed to
                # start, the same shape as LocalExecutor's missing-binary
                # OSError branch, so it comes back as a result, not a raise.
                logger.warning(
                    "sandbox exec failed to start",
                    exc_info=True,
                    extra={"sandbox": sandbox_name},
                )
                return ExecResult(
                    stdout="",
                    stderr=(
                        "The command could not be started in the sandbox: "
                        f"{type(e).__name__}"
                    ),
                    exit_code=-1,
                    truncated=False,
                    timed_out=False,
                )

            try:
                async with asyncio.timeout(timeout):
                    exit_code = await _drain_events(
                        handle, output_cap, stdout_buf, stderr_buf
                    )
            except (TimeoutError, ExecTimeoutError):
                timed_out = True
                exit_code = -1
                try:
                    await handle.kill()
                except MicrosandboxError:
                    logger.warning(
                        "failed to kill timed-out sandbox exec",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )
        finally:
            if sandbox is not None:
                try:
                    await sandbox.destroy(force=True)
                except MicrosandboxError:
                    logger.warning(
                        "failed to destroy sandbox",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )
            if shadow_root is not None:
                try:
                    shutil.rmtree(shadow_root)
                except OSError:
                    logger.warning(
                        "failed to remove sandbox shadow scratch",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )

        stdout, stdout_truncated = decode_capped(stdout_buf, output_cap)
        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            truncated=stdout_truncated or stderr_truncated,
            timed_out=timed_out,
        )
