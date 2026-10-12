"""The microVM runtime: `ExecRuntime` and `Executor` over the microsandbox SDK.

One of the few modules allowed to import `microsandbox` (the
`only-runner-imports-microsandbox` contract keeps `pypsa_app` and `agent`
off it), behind the `microvm` extra. One ephemeral libkrun microVM per call,
booting the one
guest image (`VM_IMAGE`, the Dockerfile's `guest` stage) in one of two job
classes. `tool` (every tool call but the snakemake dry-run) has no network and
runs with `runner.vmguest.tool_env`, which puts the image's baked `/opt/tools`
pixi env ahead of the base guest PATH; `dryrun` (the snakemake dry-run) has
the PUBLIC network profile instead, with the shared pixi cache bind-mounted
in so it resolves the project's own `pixi.lock` environment, and never sees
`/opt/tools`. Both share the same workdir isolation. The workdir is
bind-mounted at its real host path so file paths round-trip unchanged, and a
throwaway empty directory is bind-mounted over `<workdir>/.pypsa-app` to hide
the app-owned state directory -- the guest sees it empty and writable, its
writes land in the throwaway scratch, and the scratch is discarded after the
call so the real app state is never exposed or touched. (A tmpfs would keep
those writes off the host disk entirely, but the SDK mounts one root-owned,
leaving the non-root guest unable to write into its own shadow.) `<workdir>/.git`
is bind-mounted read-only: the api process runs git in that same checkout
later, so the guest must never be able to plant hooks or config there. Every
model-driven write goes through this mount table too - `write_text` boots the
same tool-class VM for the file tools, and staged inputs (`stage`) are placed
through the guest fs into the `.pypsa-app` shadow - so no host Python writes
a project path and the read-only `.git` holds for every tool, not just exec. The
guest uid mirrors the host process, and admission is capped globally and per
user through `runner.percall.admission.VmAdmission`. The exec event pump the
executor drives lives in `runner.percall.vmstream`, and the workdir mount triple
is `runner.vmguest.isolated_workdir_mounts`, shared with the run transport.
"""

import asyncio
import contextlib
import logging
import shutil
import tempfile
from collections.abc import AsyncGenerator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    ExecHandle,
    ExecTimeoutError,
    MicrosandboxError,
    MountConfig,
    Network,
    NetworkProfile,
    Sandbox,
)

from runner.caching import output_cache_path
from runner.control import APP_DIR
from runner.percall.admission import VmAdmission
from runner.percall.executor import (
    ExecResult,
    ExecutorError,
    JobClass,
    VmStartError,
    WriteRefusedError,
    decode_capped,
    workdir_lock,
)
from runner.percall.runtime import Runtime, RuntimeHealth, RuntimeUnavailableError
from runner.percall.vmstream import (
    _cancel_pump,
    _drain_events,
    _kill_after_truncation,
    _pump_events,
    _stream_events,
    _stream_events_bounded,
    _StreamOutcome,
)
from runner.vmguest import (
    GIT_DIR,
    cache_mount,
    download_cache_mounts,
    guest_env,
    isolated_workdir_mounts,
    readonly_mount,
    tool_env,
    workdir_mount,
)
from runner.vmhost import VmHostError, check_vm_host
from runner.vmimage import PreparedImage, VmImageError
from runner.vmlaunch import (
    GUEST_LOADED_TAG,
    VmConfigError,
    VmSpec,
    create_vm,
    make_app_dir_shadow,
    prepare_guest,
    require_pixi_cache_dir,
)

if TYPE_CHECKING:
    from runner.settings import VmSettings

logger = logging.getLogger(__name__)


def _dryrun_pixi_cache_dir(vm: "VmSettings") -> str:
    """`vm.pixi_cache_dir`, required by both the dry-run env and its mount
    table.

    `MicroVMRuntime.start()` enforces this whenever `exec_runtime ==
    "microvm"`, the only runtime that ever builds either, so the raise below
    never actually fires; it is a `VmStartError` rather than
    `RuntimeUnavailableError` (a bare `RuntimeError`) so a call that somehow
    reaches it anyway still fails the one call through `_run_exec`'s `except
    ExecutorError`, not the whole turn.
    """
    try:
        return require_pixi_cache_dir(vm.pixi_cache_dir)
    except VmConfigError as e:  # pragma: no cover - start() enforces this
        msg = "VM_PIXI_CACHE_DIR is required when AGENT_EXEC_RUNTIME=microvm"
        raise VmStartError(msg) from e


def dryrun_env(vm: "VmSettings") -> dict[str, str]:
    """The dry-run VM's whole guest environment.

    Nothing is inherited from the agent process. Unlike `tool_env`, this
    depends on `vm.pixi_cache_dir`, so it is built per call rather than held
    as a module constant.
    """
    return guest_env(_dryrun_pixi_cache_dir(vm))


# Sub-dirs of a read-only workdir that stay writable: pixi's env and
# Snakemake's lock/metadata.
_LIVE_WRITABLE_DIRS = (".pixi", ".snakemake")


def tool_volumes(
    cwd: Path,
    shadow_root: Path,
    workdir_quota_mib: int,
    readonly_paths: Sequence[Path] = (),
    *,
    workdir_readonly: bool = False,
    writable_paths: Sequence[Path] = (),
) -> dict[str, MountConfig]:
    """The tool-call VM's mount table for one call, creating the scratch
    dirs it binds.

    The workdir is mounted at its real path. `.pypsa-app` is shadowed by an
    empty writable scratch under `shadow_root`. `.git` is the real directory
    mounted read-only, so the model can inspect history but never write
    `core.hooksPath`, `core.fsmonitor` or a hook that the api process would
    then execute when it runs git in this checkout (`services/projects/git.py`,
    same uid, so git's ownership check would not trip). A workdir with no
    checkout yet gets an empty read-only shadow instead, so the guest cannot
    pre-plant a `.git` for the later clone to inherit. The guest creates the
    empty `<cwd>/.git` mountpoint on the host through the workdir share, which
    the app's checkout check (`is_checkout`) ignores. `readonly_paths`
    (the project's network records) are each bound read-only at their own
    host path, guest path == host path; a path nested under the `.pypsa-app`
    shadow (a promoted network) still surfaces, since the run transport
    already relies on nested binds working the same way.

    `workdir_readonly` (a run on the project is live) binds the workdir
    read-only, leaving `.pixi` and `.snakemake` read-write sub-binds so a
    dry-run (which only needs `.snakemake`) still works; both host dirs are
    created when missing, since a slurm run leaves no local `.pixi`. The
    guest cannot create the `.pypsa-app` and `.git` mountpoints through a
    read-only share, so those are created host-side too (the same empty
    dirs the guest would otherwise leave). `writable_paths` are extra
    read-write binds (a call's host scratch dir).
    """
    app_dir_shadow = make_app_dir_shadow(shadow_root)
    git_dir = cwd / GIT_DIR
    if not git_dir.is_dir():
        git_dir = shadow_root / "git"
        git_dir.mkdir()
    volumes = isolated_workdir_mounts(
        str(cwd),
        app_dir_shadow,
        str(git_dir),
        workdir_quota_mib,
        readonly=workdir_readonly,
    )
    if workdir_readonly:
        for name in (APP_DIR, GIT_DIR):
            with contextlib.suppress(FileExistsError):
                (cwd / name).mkdir()
        for name in _LIVE_WRITABLE_DIRS:
            sub = cwd / name
            with contextlib.suppress(FileExistsError):
                sub.mkdir()
            # Bind sources resolve host-side, so a symlink becomes an RW host bind.
            if sub.is_symlink() or not sub.is_dir():
                msg = f"{name} in the project is not a plain directory"
                raise ExecutorError(msg)
            # Each sub-bind carries the full quota, so total writes can reach ~3x.
            volumes[str(sub)] = workdir_mount(str(sub), workdir_quota_mib)
    for scratch in writable_paths:
        volumes[str(scratch)] = workdir_mount(str(scratch), workdir_quota_mib)
    for record_path in readonly_paths:
        volumes[str(record_path)] = readonly_mount(str(record_path))
    return volumes


def dryrun_volumes(
    cwd: Path,
    shadow_root: Path,
    vm: "VmSettings",
    readonly_paths: Sequence[Path] = (),
    *,
    workdir_readonly: bool = False,
    writable_paths: Sequence[Path] = (),
) -> dict[str, MountConfig]:
    """The dry-run VM's mount table, `tool_volumes` plus the shared pixi
    cache (and, when set, the shared download and output caches).

    The output cache (`output_cache_path(vm.cache_dir)`) is bound read-only
    at its real host path: the run VM stores a cacheable rule's output there
    and symlinks it back into the workdir
    (`runner.transports.microvm.run_volumes`), so a dry-run that could not
    see the cache would dangle on that symlink and fail to stat it. Unset
    (`vm.cache_dir` is `None`) skips the bind entirely, the same as an unset
    download cache.
    """
    volumes = tool_volumes(
        cwd,
        shadow_root,
        vm.workdir_quota_mib,
        readonly_paths,
        workdir_readonly=workdir_readonly,
        writable_paths=writable_paths,
    )
    pixi_cache_dir = _dryrun_pixi_cache_dir(vm)
    volumes[pixi_cache_dir] = cache_mount(pixi_cache_dir, vm.cache_quota_mib)
    volumes.update(download_cache_mounts(vm.download_cache_dir, vm.cache_quota_mib))
    if vm.cache_dir is not None:
        output_cache_dir = output_cache_path(vm.cache_dir)
        volumes[output_cache_dir] = cache_mount(
            output_cache_dir, vm.cache_quota_mib, readonly=True
        )
    return volumes


def _job_volumes(
    cwd: Path,
    shadow_root: Path,
    vm: "VmSettings",
    job: JobClass,
    readonly_paths: Sequence[Path] = (),
    *,
    workdir_readonly: bool = False,
    writable_paths: Sequence[Path] = (),
) -> dict[str, MountConfig]:
    """`dryrun_volumes` for the `dryrun` job class, `tool_volumes` otherwise -
    the one call `_run_locked` and `_stream_locked` share."""
    if job == "dryrun":
        return dryrun_volumes(
            cwd,
            shadow_root,
            vm,
            readonly_paths,
            workdir_readonly=workdir_readonly,
            writable_paths=writable_paths,
        )
    return tool_volumes(
        cwd,
        shadow_root,
        vm.workdir_quota_mib,
        readonly_paths,
        workdir_readonly=workdir_readonly,
        writable_paths=writable_paths,
    )


class MicroVMRuntime:
    """The `microvm` runtime: KVM/kernel/image checks, health, executor factory."""

    name: Runtime = "microvm"
    exec_allowed = True

    def __init__(self, vm: "VmSettings", admission: VmAdmission) -> None:
        self.vm = vm
        self.image: PreparedImage | None = None
        self.admission = admission

    @property
    def image_digest(self) -> str | None:
        """`self.image.digest`, or `None` before `start()` has resolved it."""
        return self.image.digest if self.image is not None else None

    async def start(self) -> None:
        """Validate the host, then resolve and boot-probe the one guest image
        every job class boots.

        Host and image resolution failures (`VmHostError`/`VmImageError`,
        from the shared `runner.vmhost`/`vmimage` helpers) translate to
        `RuntimeUnavailableError` so app boot (which surfaces this message)
        tells the operator exactly what to fix. The boot probe's own failure
        keeps its own message. A missing `VM_PIXI_CACHE_DIR` is checked here
        too, ahead of the image, since neither `dryrun_env`/`dryrun_volumes`
        would otherwise get a chance to name it until a dry-run call actually
        happens.
        """
        try:
            check_vm_host()
        except VmHostError as e:
            raise RuntimeUnavailableError(str(e)) from e

        if self.vm.pixi_cache_dir is None:
            msg = "VM_PIXI_CACHE_DIR is required when AGENT_EXEC_RUNTIME=microvm"
            raise RuntimeUnavailableError(msg)

        if self.vm.image is None:
            msg = "VM_IMAGE is required when AGENT_EXEC_RUNTIME=microvm"
            raise RuntimeUnavailableError(msg)

        try:
            self.image = await prepare_guest(
                self.vm.image,
                loaded_tag=GUEST_LOADED_TAG,
                rootfs_mib=self.vm.dryrun_rootfs_mib,
                cpus=self.vm.dryrun_cpus,
                memory_mib=self.vm.dryrun_memory_mib,
            )
        except VmImageError as e:
            raise RuntimeUnavailableError(str(e)) from e

    async def stop(self) -> None:
        # Every VM is ephemeral and self-destroys at the end of the call
        # that created it (MicroVMExecutor.run's finally); nothing to release.
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            runtime="microvm",
            image_digest=self.image_digest,
            kvm_available=True,
        )

    def executor_for(self, user_id: str) -> "MicroVMExecutor":
        return MicroVMExecutor(self, user_id)


async def _create_vm(
    vm_name: str,
    spec: VmSpec,
    cwd: Path,
    volumes: dict[str, MountConfig],
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
) -> Sandbox:
    """`create_vm` for one call, translating a boot failure to
    `VmStartError`; the one call `_run_locked`, `_stream_locked` and
    `_write_text_locked` share.

    The INFO boot-duration line is the per-call-VM cost measurement, the
    number the one-VM-per-file-write decision gets revisited against.
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        guest = await create_vm(
            vm_name,
            spec,
            workdir=str(cwd),
            volumes=volumes,
            ephemeral=True,
            max_duration=timeout + 30,
        )
    except MicrosandboxError:
        logger.warning("VM failed to start", exc_info=True, extra={"vm": vm_name})
        msg = "The VM failed to start"
        raise VmStartError(msg) from None
    logger.info(
        "VM booted",
        extra={"vm": vm_name, "boot_seconds": round(loop.time() - started, 3)},
    )
    return guest


async def _stage_into_guest(
    guest: Sandbox, cwd: Path, stage: Mapping[str, str]
) -> None:
    """Write staged inputs into the created VM before its command runs.

    Paths under `.pypsa-app` land in the guest's shadow scratch and vanish
    with the VM, and nothing is written on the host by this process. Missing
    ancestor directories are created one by one, suppressing the raise on an
    already-existing one, since a genuinely failed mkdir resurfaces as the
    write's own error.
    """
    for rel, content in stage.items():
        target = cwd / rel
        for parent in reversed(target.parents):
            if parent == cwd or not parent.is_relative_to(cwd):
                continue
            with contextlib.suppress(MicrosandboxError):
                await guest.fs.mkdir(str(parent))
        await guest.fs.write(str(target), content.encode())


# Bounds a write_text call's VM lifetime. No command runs inside, so a
# minute is generous (create_vm's max_duration adds its own 30 s on top).
_WRITE_TEXT_TIMEOUT = 60


def _staging_failed() -> ExecResult:
    """The result reported when staged inputs could not be placed in the VM."""
    return ExecResult(
        stdout="",
        stderr="The call's staged inputs could not be written into the VM",
        exit_code=-1,
        truncated=False,
        timed_out=False,
    )


async def _destroy_vm(
    guest: Sandbox | None, shadow_root: Path | None, vm_name: str
) -> None:
    """Destroy the call's VM and discard its shadow scratch, both
    best-effort."""
    if guest is not None:
        try:
            await guest.destroy(force=True)
        except MicrosandboxError:
            logger.warning(
                "failed to destroy VM",
                exc_info=True,
                extra={"vm": vm_name},
            )
    if shadow_root is not None:
        try:
            shutil.rmtree(shadow_root)
        except OSError:
            logger.warning(
                "failed to remove VM shadow scratch",
                exc_info=True,
                extra={"vm": vm_name},
            )


class MicroVMExecutor:
    """One ephemeral libkrun microVM per `run` call, scoped to one user."""

    # The guest mounts an empty scratch over `.pypsa-app` (`tool_volumes`).
    shadows_app_dir = True

    def __init__(self, runtime: MicroVMRuntime, user_id: str) -> None:
        self._runtime = runtime
        self._user_id = user_id

    async def run(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        readonly_paths: Sequence[Path] = (),
        stage: Mapping[str, str] | None = None,
        workdir_readonly: bool = False,
        writable_paths: Sequence[Path] = (),
    ) -> ExecResult:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        # Workdir lock first: a call queued behind another on the same project
        # must not hold a VM slot while nothing of its own is running.
        async with (
            workdir_lock(resolved_cwd),
            self._runtime.admission.slot(self._user_id),
        ):
            return await self._run_locked(
                argv,
                resolved_cwd,
                timeout,
                output_cap,
                job,
                readonly_paths,
                stage,
                workdir_readonly=workdir_readonly,
                writable_paths=writable_paths,
            )

    async def write_text(
        self, path: str, content: str, cwd: Path, *, workdir_readonly: bool = False
    ) -> None:
        """Write one workdir-relative file through the VM's own filesystem.

        Boots the same tool-class VM as an exec call, with the same mount
        table, so the write obeys the same policy. A visible path lands on
        the host through the workdir bind, `.git` is read-only and refuses,
        `.pypsa-app` is the throwaway shadow. No command runs.
        """
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        async with (
            workdir_lock(resolved_cwd),
            self._runtime.admission.slot(self._user_id),
        ):
            await self._write_text_locked(
                path, content, resolved_cwd, workdir_readonly=workdir_readonly
            )

    async def _write_text_locked(
        self, path: str, content: str, cwd: Path, *, workdir_readonly: bool = False
    ) -> None:
        runtime = self._runtime
        spec = self._vm_spec("tool")
        vm_name = f"write-{uuid4().hex[:12]}"
        guest: Sandbox | None = None
        shadow_root: Path | None = None
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
            volumes = tool_volumes(
                cwd,
                shadow_root,
                runtime.vm.workdir_quota_mib,
                workdir_readonly=workdir_readonly,
            )
            guest = await _create_vm(vm_name, spec, cwd, volumes, _WRITE_TEXT_TIMEOUT)
            try:
                await _stage_into_guest(guest, cwd, {path: content})
            except MicrosandboxError:
                logger.warning(
                    "VM refused a write",
                    exc_info=True,
                    extra={"vm": vm_name},
                )
                msg = (
                    f"The write to {path!r} was refused inside the VM. "
                    "If the path is read-only there, pick a visible path "
                    "inside the project directory."
                )
                raise WriteRefusedError(msg) from None
            logger.info(
                "VM write_text completed",
                extra={
                    "vm": vm_name,
                    "write_seconds": round(loop.time() - started, 3),
                },
            )
        finally:
            await _destroy_vm(guest, shadow_root, vm_name)

    def _vm_spec(self, job: JobClass) -> "VmSpec":
        """The per-job-class inputs to `create_vm`. Both job classes boot the
        same `runtime.image`; only sizing, network and env vary. Everything
        else (admission, workdir lock, ephemeral, max_duration, exec_stream,
        output cap, destroy in `finally`) is shared by every job class."""
        runtime = self._runtime
        vm = runtime.vm
        image = runtime.image
        if image is None:  # pragma: no cover, unreachable under microvm
            # start() always populates this before an executor is ever handed
            # out.
            msg = "The guest image is not available"
            raise VmStartError(msg)
        if job == "dryrun":
            return VmSpec(
                image=image,
                cpus=vm.dryrun_cpus,
                memory_mib=vm.dryrun_memory_mib,
                rootfs_mib=vm.dryrun_rootfs_mib,
                network=Network.from_profiles(NetworkProfile.PUBLIC),
                env=dryrun_env(vm),
            )
        return VmSpec(
            image=image,
            cpus=vm.tool_cpus,
            memory_mib=vm.tool_memory_mib,
            rootfs_mib=vm.tool_rootfs_mib,
            network=Network.none(),
            env=tool_env(),
        )

    async def _run_locked(  # noqa: PLR0913 mirrors run, one call per VM
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        job: JobClass,
        readonly_paths: Sequence[Path] = (),
        stage: Mapping[str, str] | None = None,
        *,
        workdir_readonly: bool = False,
        writable_paths: Sequence[Path] = (),
    ) -> ExecResult:
        runtime = self._runtime
        vm = runtime.vm
        spec = self._vm_spec(job)
        vm_name = f"{job}-{uuid4().hex[:12]}"
        guest: Sandbox | None = None
        handle: ExecHandle | None = None
        shadow_root: Path | None = None
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        exit_code = -1
        timed_out = False

        try:
            # Host-uid-owned scratch holding the empty dirs `tool_volumes`/
            # `dryrun_volumes` bind over `.pypsa-app` (and `.git` when there is
            # no checkout yet). Discarded in the finally so nothing survives
            # the call.
            shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
            volumes = _job_volumes(
                cwd,
                shadow_root,
                vm,
                job,
                readonly_paths,
                workdir_readonly=workdir_readonly,
                writable_paths=writable_paths,
            )
            guest = await _create_vm(vm_name, spec, cwd, volumes, timeout)

            if stage:
                try:
                    await _stage_into_guest(guest, cwd, stage)
                except MicrosandboxError:
                    # The VM booted and only placing the inputs failed, the
                    # same result-not-raise shape as the exec-start failure
                    # below.
                    logger.warning(
                        "failed to stage inputs into the VM",
                        exc_info=True,
                        extra={"vm": vm_name},
                    )
                    return _staging_failed()

            try:
                handle = await guest.exec_stream(
                    argv[0], argv[1:], cwd=str(cwd), timeout=timeout
                )
            except MicrosandboxError as e:
                # The VM itself booted; only the exec inside it failed to
                # start, the same shape as LocalExecutor's missing-binary
                # OSError branch, so it comes back as a result, not a raise.
                logger.warning(
                    "VM exec failed to start",
                    exc_info=True,
                    extra={"vm": vm_name},
                )
                return ExecResult(
                    stdout="",
                    stderr=(
                        "The command could not be started in the VM: "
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
                        "failed to kill timed-out VM exec",
                        exc_info=True,
                        extra={"vm": vm_name},
                    )
        finally:
            await _destroy_vm(guest, shadow_root, vm_name)

        stdout, stdout_truncated = decode_capped(stdout_buf, output_cap)
        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            truncated=stdout_truncated or stderr_truncated,
            timed_out=timed_out,
        )

    async def stream(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        readonly_paths: Sequence[Path] = (),
        stage: Mapping[str, str] | None = None,
        workdir_readonly: bool = False,
        writable_paths: Sequence[Path] = (),
    ) -> AsyncGenerator[str | ExecResult]:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        # Workdir lock first: a call queued behind another on the same project
        # must not hold a VM slot while nothing of its own is running.
        async with (
            workdir_lock(resolved_cwd),
            self._runtime.admission.slot(self._user_id),
        ):
            gen = self._stream_locked(
                argv,
                resolved_cwd,
                timeout,
                output_cap,
                job,
                readonly_paths,
                stage,
                workdir_readonly=workdir_readonly,
                writable_paths=writable_paths,
            )
            # `async for` alone never closes an early-abandoned generator;
            # aclosing forces _stream_locked's own finally (guest.destroy)
            # to run the moment this generator is closed too.
            async with contextlib.aclosing(gen):
                async for item in gen:
                    yield item

    async def _stream_locked(  # noqa: PLR0913 mirrors stream, one call per VM
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        job: JobClass,
        readonly_paths: Sequence[Path] = (),
        stage: Mapping[str, str] | None = None,
        *,
        workdir_readonly: bool = False,
        writable_paths: Sequence[Path] = (),
    ) -> AsyncGenerator[str | ExecResult]:
        runtime = self._runtime
        vm = runtime.vm
        spec = self._vm_spec(job)
        vm_name = f"{job}-{uuid4().hex[:12]}"
        guest: Sandbox | None = None
        shadow_root: Path | None = None
        pump: asyncio.Task[None] | None = None
        stderr_buf = bytearray()
        outcome = _StreamOutcome()
        # Set on an exec-start (or staging) failure instead of yielded
        # immediately, so the `finally` below destroys the VM before the
        # consumer sees any result, matching the normal path's own final
        # yield.
        start_failure: ExecResult | None = None

        try:
            # Host-uid-owned scratch holding the empty dirs `tool_volumes`/
            # `dryrun_volumes` bind over `.pypsa-app` (and `.git` when there is
            # no checkout yet). Discarded in the finally so nothing survives
            # the call.
            shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
            volumes = _job_volumes(
                cwd,
                shadow_root,
                vm,
                job,
                readonly_paths,
                workdir_readonly=workdir_readonly,
                writable_paths=writable_paths,
            )
            guest = await _create_vm(vm_name, spec, cwd, volumes, timeout)

            if stage:
                try:
                    await _stage_into_guest(guest, cwd, stage)
                except MicrosandboxError:
                    # The VM booted and only placing the inputs failed, the
                    # same shape as the exec-start failure below.
                    logger.warning(
                        "failed to stage inputs into the VM",
                        exc_info=True,
                        extra={"vm": vm_name},
                    )
                    start_failure = _staging_failed()

            handle: ExecHandle | None = None
            if start_failure is None:
                try:
                    handle = await guest.exec_stream(
                        argv[0], argv[1:], cwd=str(cwd), timeout=timeout
                    )
                except MicrosandboxError as e:
                    # The VM itself booted; only the exec inside it failed to
                    # start, the same shape as LocalExecutor's missing-binary
                    # OSError branch, so it comes back as a result, not a raise.
                    logger.warning(
                        "VM exec failed to start",
                        exc_info=True,
                        extra={"vm": vm_name},
                    )
                    start_failure = ExecResult(
                        stdout="",
                        stderr=(
                            "The command could not be started in the VM: "
                            f"{type(e).__name__}"
                        ),
                        exit_code=-1,
                        truncated=False,
                        timed_out=False,
                    )
            if handle is not None:
                events = _stream_events(handle, output_cap, stderr_buf, outcome)
                queue: asyncio.Queue[str | None] = asyncio.Queue()
                pump = asyncio.create_task(
                    _pump_events(events, queue, outcome, handle, vm_name)
                )
                async for line in _stream_events_bounded(
                    queue, handle, outcome, timeout, vm_name
                ):
                    yield line

                # the deadline-expiry path (_drain_events_after_deadline)
                # already killed the exec whenever it set outcome.timed_out,
                # and the pump already killed it directly whenever the
                # backlog cap tripped (outcome.killed); only the oversized-
                # single-line path inside _stream_events still needs one here.
                if outcome.truncated and not outcome.killed:
                    await _kill_after_truncation(
                        handle,
                        vm_name,
                        "failed to kill VM exec after an oversized output line",
                    )
        finally:
            if pump is not None:
                await _cancel_pump(pump)
            await _destroy_vm(guest, shadow_root, vm_name)

        if start_failure is not None:
            yield start_failure
            return

        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        yield ExecResult(
            stdout="",
            stderr=stderr,
            exit_code=(
                -1 if (outcome.timed_out or outcome.truncated) else outcome.exit_code
            ),
            truncated=outcome.truncated or stderr_truncated,
            timed_out=outcome.timed_out,
            line_truncated=outcome.truncated,
        )
