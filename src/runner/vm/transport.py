"""Transport that runs each job's wrapper as a named, detached microVM.

`MicroVMTransport` inherits the host-side file operations from `LocalFiles`,
the run's control directory and workdir being bind-mounted at their real host
paths. It resolves a run to its VM (`run-<job_id>`) through a `VmHost` instead
of a host pid. `spawn_detached` boots the VM idle and daemonises the wrapper
with `setsid` in the guest, since a wrapper run as the VM's own detached main
command dies before its first line. The `VmCap` slot is held through
`vm.detach()`, so concurrent spawns cannot both pass `max_vms`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shlex
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from microsandbox import (
    MicrosandboxError,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    StopTimeoutError,
)

from runner import control
from runner.errors import LaunchError, RunnerBusyError
from runner.models import UsageSample
from runner.transports.local_files import LocalFiles
from runner.vm.host import (
    KIND_RUN,
    LABEL_JOB,
    LABEL_KIND,
    LABEL_WORKDIR,
    kvm_available,
)
from runner.vm.mounts import STOP_TIMEOUT, make_app_dir_shadow, run_volumes

if TYPE_CHECKING:
    from runner.config import RunnerConfig
    from runner.transport import VmHealth
    from runner.vm.handle import Vm
    from runner.vm.host import VmHost

logger = logging.getLogger(__name__)

_RUN_PREFIX = "run-"
# The control file holding a run VM's size and wall-clock span.
_VM_FILE = "vm.json"


def vm_name(job_id: str) -> str:
    """The VM a job runs in, prefixed so a listing can pick out runs."""
    return f"{_RUN_PREFIX}{job_id}"


def _shadow_root(job_id: str) -> Path:
    """Scratch that shadows this run's `.pypsa-app` mount inside the guest."""
    return Path(tempfile.gettempdir()) / "runner-shadow" / job_id


def _make_run_bind_dirs(shadow_root: Path, config: RunnerConfig) -> None:
    """Create the `.pypsa-app` shadow scratch and the output-cache root, which a bind
    needs before boot."""
    make_app_dir_shadow(shadow_root)
    if config.site_tier is not None:
        Path(config.site_tier).mkdir(parents=True, exist_ok=True)


class MicroVMTransport(LocalFiles):
    """Runs each job in its own named, detached microVM."""

    def __init__(self, config: RunnerConfig, host: VmHost) -> None:
        super().__init__(config.launch_timeout)
        self._config = config
        self._host = host
        # Job ids `terminate` saw with no VM yet, so a cancel mid-boot still wins.
        self._cancelled_during_launch: set[str] = set()
        self._span_lock = asyncio.Lock()

    async def start(self) -> None:
        """Reconcile every VM this backend already owns, an error propagating as the
        boot refusal."""
        for vm in await self._host.attached(KIND_RUN):
            await self._reconcile(vm)

    def _job_and_workdir(self, vm: Vm) -> tuple[str, str]:
        job_id = vm.labels.get(LABEL_JOB)
        workdir = vm.labels.get(LABEL_WORKDIR) or vm.workdir
        if job_id is None:
            job_id = vm.name.removeprefix(_RUN_PREFIX)
        if workdir is None:
            msg = f"run VM {vm.name!r} has no workdir"
            raise LaunchError(msg)
        return job_id, workdir

    async def _reconcile(self, vm: Vm) -> None:
        """Destroy a dead VM and an orphan missing its `run.sh` marker, leave the rest
        running."""
        if not vm.live:
            await vm.destroy(force=True)
            return
        job_id, workdir = self._job_and_workdir(vm)
        marker = control.control_file(workdir, job_id, control.RUN_SCRIPT)
        if not Path(marker).is_file():  # noqa: ASYNC240 single cheap local-FS stat
            # A stop that times out still proceeds to the forced destroy.
            with contextlib.suppress(StopTimeoutError):
                await vm.stop(STOP_TIMEOUT)
            await vm.destroy(force=True)
            return
        logger.info(
            "reattached run VM",
            extra={"job_id": job_id, "vm": vm.name},
        )

    async def stop(self) -> None:
        """A no-op, detached VMs outlive the runner."""

    def vm_health(self) -> VmHealth:
        return self._host.health()

    async def probe(self) -> str | None:
        return None if kvm_available() else "KVM is not available on this host"

    async def _create_vm(
        self,
        name: str,
        job_id: str,
        workdir: str,
        max_duration: float | None,
        shadow_root: Path,
    ) -> Vm:
        """Boot the run's VM idle, holding its slot until `detach` or `destroy`.

        The shadow root stays this transport's, `release` removes it.
        """
        host = self._host
        return await host.create(
            name,
            "run",
            workdir=workdir,
            mounts=run_volumes(
                workdir,
                job_id,
                pixi=host.pixi,
                settings=host.settings,
                site_tier=self._config.site_tier,
                shadow_root=shadow_root,
                legacy_cache_dir=host.legacy_cache_dir,
            ),
            ephemeral=False,
            detached=True,
            labels={LABEL_KIND: KIND_RUN, LABEL_JOB: job_id, LABEL_WORKDIR: workdir},
            max_duration=max_duration,
            idle_timeout=None,
            shadow_root=None,
            busy=RunnerBusyError,
            wait=0,
        )

    async def _launch_wrapper(self, vm: Vm, script: str, workdir: str) -> None:
        """Start the run's wrapper as a daemon inside the booted guest.

        `setsid` plus closed stdio lets `shell` return at once while the wrapper keeps
        running.
        """
        start = f"setsid bash {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
        await vm.shell(start, cwd=workdir, timeout=STOP_TIMEOUT)

    async def _replace_stale_vm(
        self,
        name: str,
        job_id: str,
        workdir: str,
        max_duration: float | None,
        shadow_root: Path,
    ) -> Vm | None:
        """Handle `SandboxAlreadyExistsError`, `None` for a relaunch of a live
        duplicate, else a fresh VM."""
        existing = await self._host.get(name)
        if existing is not None and existing.live:
            return None
        if existing is not None:
            await existing.destroy(force=True)
        try:
            return await self._create_vm(
                name, job_id, workdir, max_duration, shadow_root
            )
        except MicrosandboxError as e:
            logger.warning(
                "run VM failed to start",
                exc_info=True,
                extra={"job_id": job_id},
            )
            msg = "The run VM failed to start"
            raise LaunchError(msg) from e

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        """Boot the run's VM and daemonise its wrapper, `RunnerBusyError` at the cap."""
        try:
            await self._spawn_in_slot(
                script, job_id=job_id, workdir=workdir, max_duration=max_duration
            )
        except RunnerBusyError:
            # No post-create tombstone check runs, so consume it here.
            self._cancelled_during_launch.discard(job_id)
            raise

    async def _destroy_quietly(self, vm: Vm, job_id: str, why: str) -> None:
        """Destroy `vm`, logging a `MicrosandboxError` instead of raising it."""
        try:
            await vm.destroy(force=True)
        except MicrosandboxError:
            logger.warning(
                "failed to destroy run VM after %s",
                why,
                exc_info=True,
                extra={"job_id": job_id},
            )

    async def _spawn_in_slot(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None,
    ) -> None:
        name = vm_name(job_id)

        # A stale tombstone from an earlier attempt would self-destruct this spawn.
        self._cancelled_during_launch.discard(job_id)

        shadow_root = _shadow_root(job_id)
        await asyncio.to_thread(_make_run_bind_dirs, shadow_root, self._config)

        vm: Vm | None
        started_at = time.time()
        try:
            vm = await self._create_vm(name, job_id, workdir, max_duration, shadow_root)
        except SandboxAlreadyExistsError:
            vm = await self._replace_stale_vm(
                name, job_id, workdir, max_duration, shadow_root
            )
            if vm is None:
                return
        except MicrosandboxError as e:
            # No post-create tombstone check runs, so consume it here.
            self._cancelled_during_launch.discard(job_id)
            logger.warning(
                "run VM failed to start",
                exc_info=True,
                extra={"job_id": job_id},
            )
            msg = "The run VM failed to start"
            raise LaunchError(msg) from e

        if job_id in self._cancelled_during_launch:
            # `terminate` ran mid-boot and left a tombstone, so the cancel wins.
            self._cancelled_during_launch.discard(job_id)
            await self._destroy_quietly(vm, job_id, "a cancel during launch")
            msg = "The run was cancelled while its VM was starting"
            raise LaunchError(msg)

        # A failure here leaves an idle VM holding a `max_vms` slot, so tear it down.
        try:
            await self._launch_wrapper(vm, script, workdir)
        except MicrosandboxError as e:
            await self._destroy_quietly(vm, job_id, "a failed wrapper launch")
            logger.warning(
                "run wrapper failed to launch",
                exc_info=True,
                extra={"job_id": job_id},
            )
            msg = "The run VM failed to start"
            raise LaunchError(msg) from e
        except BaseException:
            # A cancel mid-launch must not leak the slot.
            await asyncio.shield(self._destroy_quietly(vm, job_id, "an abort"))
            raise

        try:
            await vm.detach()
        except BaseException:
            await asyncio.shield(self._destroy_quietly(vm, job_id, "a failed detach"))
            raise
        # Only a launched run is metered, a failed launch leaves no span to bill.
        record = {
            "cpus": self._host.settings.resolved_run_cpus,
            "started_at": started_at,
        }
        await self.write_file(
            str(control.control_file(workdir, job_id, _VM_FILE)), json.dumps(record)
        )

    async def _read_span(self, job_id: str, workdir: str) -> dict[str, float] | None:
        path = str(control.control_file(workdir, job_id, _VM_FILE))
        size = await self.file_size(path)
        if size is None:
            return None
        raw = (await self.read_range(path, 0, size)).decode("utf-8")
        span = json.loads(raw)
        if not isinstance(span, dict) or "started_at" not in span:
            msg = f"{_VM_FILE} of run {job_id} is not a span record"
            raise ValueError(msg)
        return span

    async def _exited_at(self, job_id: str, workdir: str) -> float | None:
        """When the wrapper wrote the run's exit file, `None` before it has."""
        path = Path(control.control_file(workdir, job_id, control.EXIT_FILE))
        try:
            stat = await asyncio.to_thread(path.stat)
        except FileNotFoundError:
            return None
        return stat.st_mtime

    async def _mark_stopped(self, job_id: str, workdir: str) -> None:
        """Stamp the run's `stopped_at`, the first call wins."""
        async with self._span_lock:
            span = await self._read_span(job_id, workdir)
            if span is None or "stopped_at" in span:
                return
            span["stopped_at"] = time.time()
            await self.write_file(
                str(control.control_file(workdir, job_id, _VM_FILE)), json.dumps(span)
            )

    async def usage(
        self,
        job_id: str,
        workdir: str,
        *,
        final: bool = False,  # noqa: ARG002 the span is exact, `final` changes nothing
    ) -> list[UsageSample]:
        """Core-seconds the run's VM held, from the wall clock in its control dir.

        The span ends at the first of a stop and the wrapper's exit file, so a run
        that exits on its own is not billed until a late `release`.
        """
        # The lock keeps the read out of `_mark_stopped`'s truncating rewrite.
        async with self._span_lock:
            span = await self._read_span(job_id, workdir)
        if span is None:
            return []
        exited_at = await self._exited_at(job_id, workdir)
        end = span.get("stopped_at", time.time())
        if exited_at is not None:
            end = min(end, exited_at)
        seconds = max(0.0, end - span["started_at"])
        return [
            UsageSample(
                job_id="vm",
                unit="core_second",
                quantity=span["cpus"] * seconds,
                watermark=seconds,
            )
        ]

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        vm = await self._host.get(vm_name(job_id))
        if vm is not None and vm.live:
            return True
        return await self._launching(job_id, workdir)

    async def terminate(
        self,
        job_id: str,
        workdir: str,
        *,
        force: bool = False,
    ) -> bool:
        await self._mark_stopped(job_id, workdir)
        vm = await self._host.get(vm_name(job_id))
        if vm is not None:
            try:
                if force:
                    await vm.kill(STOP_TIMEOUT)
                else:
                    try:
                        await vm.stop(STOP_TIMEOUT)
                    except StopTimeoutError:
                        await vm.kill(STOP_TIMEOUT)
            except SandboxNotFoundError:
                # A VM still booting is listed before `stop` can reach it.
                pass
            else:
                return True
        self._cancelled_during_launch.add(job_id)
        return False

    async def release(
        self,
        job_id: str,
        workdir: str,
    ) -> None:
        """Destroy the run's VM, if any, and drop its shadow scratch.

        Idempotent. A `MicrosandboxError` is logged and left to the next boot's sweep.
        It also clears any `_cancelled_during_launch` tombstone, which bounds that set.
        """
        self._cancelled_during_launch.discard(job_id)
        await self._mark_stopped(job_id, workdir)
        try:
            vm = await self._host.get(vm_name(job_id))
            if vm is not None:
                await vm.destroy(force=True)
        except MicrosandboxError:
            logger.warning(
                "failed to release run VM",
                exc_info=True,
                extra={"job_id": job_id},
            )
            return
        await asyncio.to_thread(
            shutil.rmtree, str(_shadow_root(job_id)), ignore_errors=True
        )
