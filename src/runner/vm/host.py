"""The VM host: host checks, labels and kinds, the one slot cap, `VmHost`.

`VmHost.create` is the one caller of `Sandbox.create` for a job VM, the boot
probe in `image.py` being the other. `kvm_available`, `kernel_version`,
`host_cpu_count` and `host_memory_mib` are pure host facts, run unconditionally
in the unit suite.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

from microsandbox import (
    Image,
    RootDisk,
    Sandbox,
    SandboxNotFoundError,
    SecurityProfile,
)

from runner.errors import VmHostError, VmImageError
from runner.transport import VmHealth
from runner.vm.handle import LIVE_STATUSES, Vm, remove_shadow_root
from runner.vm.image import prepare_guest
from runner.vm.spec import vm_spec
from runner.vm.views import ViewRoot, check_view_roots

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from microsandbox import MountConfig, SandboxHandle

    from runner.calls.call import JobClass
    from runner.exechost.settings import VmSettings
    from runner.models import ViewRootStatus
    from runner.pixi import PixiLayout
    from runner.vm.image import PreparedImage
    from runner.vm.spec import VmSpec

# One tag for the pixi guest tarball, whatever its own image name.
GUEST_LOADED_TAG = "pypsa-app-vm:loaded"

# Read back by the transport's reattach sweep.
LABEL_KIND = "pypsa-app.kind"
LABEL_JOB = "pypsa-app.job"
LABEL_WORKDIR = "pypsa-app.workdir"
KIND_RUN = "run"
KIND_CALL = "call"

_BUSY_DETAIL = "All VM slots are busy, retry in a moment"
_POLL_INTERVAL = 0.5

# virtio-vsock and pidfd support land at 5.6.
KERNEL_FLOOR = (5, 6)

_MEMINFO_PATH = Path("/proc/meminfo")


def kvm_available(device: Path = Path("/dev/kvm")) -> bool:
    """True when the KVM device node can be read, written and really opened.

    `os.access` alone can pass where `open()` is still refused.
    """
    if not device.exists() or not os.access(device, os.R_OK | os.W_OK):
        return False
    try:
        fd = os.open(device, os.O_RDWR)
    except OSError:
        return False
    os.close(fd)
    return True


def kernel_version(release: str | None = None) -> tuple[int, int]:
    """Parse `(major, minor)` from a uname release string."""
    text = release if release is not None else os.uname().release
    major, minor = text.split(".")[:2]
    return int(major), int(minor)


def host_cpu_count() -> int:
    """The number of CPUs this process may use, per its scheduler affinity mask."""
    return len(os.sched_getaffinity(0))


def _read_meminfo() -> str:
    return _MEMINFO_PATH.read_text()


def host_memory_mib() -> int:
    """Host `MemTotal` from `/proc/meminfo`, floored from kiB to MiB."""
    for line in _read_meminfo().splitlines():
        if line.startswith("MemTotal:"):
            kib = int(line.split()[1])
            return kib // 1024
    msg = "MemTotal not found in /proc/meminfo"
    raise VmHostError(msg)


def check_vm_host(device: Path = Path("/dev/kvm")) -> None:
    """Raise `VmHostError` naming the first failing check, KVM device access then the
    kernel floor."""
    if not kvm_available(device):
        msg = f"KVM device {device} is missing or not accessible"
        raise VmHostError(msg)

    major, minor = kernel_version()
    if (major, minor) < KERNEL_FLOOR:
        floor_major, floor_minor = KERNEL_FLOOR
        msg = f"kernel {major}.{minor} is older than {floor_major}.{floor_minor}"
        raise VmHostError(msg)


async def _create_sandbox(  # noqa: PLR0913 one call fanning out every Sandbox.create knob its callers vary
    name: str,
    spec: VmSpec,
    *,
    workdir: str,
    volumes: dict[str, MountConfig],
    ephemeral: bool,
    max_duration: float | None,
    detached: bool,
    labels: dict[str, str] | None,
    idle_timeout: float | None,
) -> Sandbox:
    return await Sandbox.create(
        name,
        image=Image.oci(spec.image.ref, root_disk=RootDisk.managed(spec.rootfs_mib)),
        cpus=spec.cpus,
        memory=spec.memory_mib,
        security=SecurityProfile.RESTRICTED,
        user=f"{os.getuid()}:{os.getgid()}",
        network=spec.network,
        workdir=workdir,
        env=spec.env,
        volumes=volumes,
        ephemeral=ephemeral,
        detached=detached,
        labels=labels,
        max_duration=max_duration,
        idle_timeout=idle_timeout,
        pull_policy=spec.image.pull_policy,
    )


async def _list_labelled(kind: str) -> AsyncIterator[SandboxHandle]:
    """Every SDK handle labelled `kind`, walking the pages of `list_with`."""
    cursor: str | None = None
    while True:
        page = await Sandbox.list_with(cursor=cursor, labels={LABEL_KIND: kind})
        for handle in page.sandboxes:
            yield handle
        cursor = page.next_cursor
        if cursor is None:
            return


async def live_vm_names() -> set[str]:
    """Names of the live (`STARTING` or `RUNNING`) VMs of either kind."""
    names: set[str] = set()
    for kind in (KIND_RUN, KIND_CALL):
        names.update(
            [h.name async for h in _list_labelled(kind) if h.status in LIVE_STATUSES]
        )
    return names


class VmCap:
    """The one in-process cap on run and call VMs together.

    Reservations are refcounted per VM name so a live run VM relaunches at the cap
    and a name held twice stays reserved until its last holder exits.
    """

    def __init__(self, max_vms: int, busy_wait: float) -> None:
        self.max_vms = max_vms
        self.busy_wait = busy_wait
        self._lock = asyncio.Lock()
        self._reserved: dict[str, int] = {}

    async def reserve(
        self,
        name: str,
        *,
        wait: float,
        busy: type[Exception],
    ) -> None:
        """Hold a slot for VM `name`, raising `busy` after `wait` seconds."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            async with self._lock:
                others = (await live_vm_names() | self._reserved.keys()) - {name}
                if len(others) < self.max_vms:
                    self._reserved[name] = self._reserved.get(name, 0) + 1
                    return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise busy(_BUSY_DETAIL)
            await asyncio.sleep(min(_POLL_INTERVAL, remaining))

    def release(self, name: str) -> None:
        """Drop one hold on `name`'s slot."""
        self._reserved[name] -= 1
        if self._reserved[name] == 0:
            del self._reserved[name]


class VmHost:
    """The microVM substrate of one exec host, one guest image and one cap.

    `start()` is the boot refusal, `VmHostError`/`VmImageError` propagating raw.
    """

    def __init__(
        self,
        settings: VmSettings,
        cap: VmCap,
        legacy_cache_dir: str | None = None,
    ) -> None:
        self.settings = settings
        self.cap = cap
        self.legacy_cache_dir = legacy_cache_dir
        self.view_roots: list[ViewRoot] = []
        if settings.store_dir:
            self.view_roots.append(ViewRoot("store", Path(settings.store_dir)))
        if legacy_cache_dir:
            self.view_roots.append(ViewRoot("snakemake_cache", Path(legacy_cache_dir)))
        self._view_statuses: list[ViewRootStatus] = []
        self._image: PreparedImage | None = None

    @property
    def pixi(self) -> PixiLayout:
        """The pixi layout every mount table needs."""
        layout = self.settings.pixi_layout
        if layout is None:
            msg = "VM_PIXI_DIR is required when EXEC_RUNTIME=microvm"
            raise VmHostError(msg)
        return layout

    @property
    def image(self) -> PreparedImage:
        """The boot-probed guest image."""
        if self._image is None:
            msg = "the VM host has not been started"
            raise VmHostError(msg)
        return self._image

    @property
    def image_digest(self) -> str | None:
        """The image's manifest digest, `None` before `start()` resolved it."""
        return self._image.digest if self._image is not None else None

    async def start(self) -> None:
        """Check the host, pixi dir and view roots, then boot-probe the guest image."""
        check_vm_host()
        _ = self.pixi
        self._check_views()
        settings = self.settings
        if settings.image is None:
            msg = "VM_IMAGE is required when EXEC_RUNTIME=microvm"
            raise VmImageError(msg)
        self._image = await prepare_guest(
            settings.image,
            loaded_tag=GUEST_LOADED_TAG,
            rootfs_mib=min(
                settings.tool_rootfs_mib,
                settings.dryrun_rootfs_mib,
                settings.install_rootfs_mib,
                settings.run_rootfs_mib,
            ),
        )

    def _check_views(self) -> None:
        """Refuse to boot unless the store is configured and every view root works."""
        if not self.settings.store_dir:
            msg = "VM_STORE_DIR is required when EXEC_RUNTIME=microvm"
            raise VmHostError(msg)
        if self.legacy_cache_dir:
            # A fresh projects volume starts empty. Without parents a missing
            # volume still refuses to boot.
            with contextlib.suppress(OSError):
                Path(self.legacy_cache_dir).mkdir(exist_ok=True)
        self._view_statuses = check_view_roots(self.view_roots)
        failed = [s for s in self._view_statuses if not s.ok]
        if failed:
            lines = "; ".join(f"{s.name} {s.path}: {s.detail}" for s in failed)
            msg = f"view roots unusable, no bind fallback: {lines}"
            raise VmHostError(msg)

    async def stop(self) -> None:
        """A no-op, detached run VMs outlive the host, call VMs end with their call."""

    def health(self) -> VmHealth:
        """The guest image, run sizing and host facts, as the transport reports them."""
        return VmHealth(
            kvm_available=self._image is not None,
            image_digest=self.image_digest,
            vm_cpus=self.settings.resolved_run_cpus,
            vm_memory_mib=self.settings.resolved_run_memory_mib(self.cap.max_vms),
            max_vms=self.cap.max_vms,
            host_memory_mib=host_memory_mib(),
            view_roots=self._view_statuses,
        )

    async def create(  # noqa: PLR0913 one call fanning out every knob its two job kinds vary
        self,
        name: str,
        job_class: JobClass,
        *,
        workdir: str,
        mounts: dict[str, MountConfig],
        ephemeral: bool,
        detached: bool,
        labels: dict[str, str],
        max_duration: float | None,
        idle_timeout: float | None = None,
        shadow_root: Path | None = None,
        busy: type[Exception],
        wait: float,
    ) -> Vm:
        """Reserve a slot and boot a VM of `job_class`, the `Vm` owning the slot and
        `shadow_root`.

        A failure propagates after releasing the slot and removing `shadow_root`.
        """
        reserved = False
        try:
            spec = vm_spec(
                self.settings, job_class, self.image, max_vms=self.cap.max_vms
            )
            await self.cap.reserve(name, wait=wait, busy=busy)
            reserved = True
            boot_started = asyncio.get_running_loop().time()
            sandbox = await _create_sandbox(
                name,
                spec,
                workdir=workdir,
                volumes=mounts,
                ephemeral=ephemeral,
                max_duration=max_duration,
                detached=detached,
                labels=labels,
                idle_timeout=idle_timeout,
            )
        except BaseException:
            if reserved:
                self.cap.release(name)
            await remove_shadow_root(shadow_root, name)
            raise
        vm = Vm(
            name,
            sandbox,
            created=True,
            cap=self.cap,
            shadow_root=shadow_root,
            labels=labels,
            workdir=workdir,
        )
        vm.boot_started = boot_started
        return vm

    async def attached(self, kind: str) -> list[Vm]:
        """Every VM labelled `kind`, dead ones included, holding no slot."""
        return [Vm(h.name, h, created=False) async for h in _list_labelled(kind)]

    async def get(self, name: str) -> Vm | None:
        """The VM named `name`, `None` when the SDK does not know it."""
        try:
            handle = await Sandbox.get(name)
        except SandboxNotFoundError:
            return None
        return Vm(name, handle, created=False)
