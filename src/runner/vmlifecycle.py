"""The VM lifecycle module, the only one under `src/runner/` calling `Sandbox.create`.

`VmCap` counts live and reserved VMs of both kinds, so they share `max_vms` slots.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    Image,
    MicrosandboxError,
    Network,
    RootDisk,
    Sandbox,
    SandboxStatus,
    SecurityProfile,
)

from runner.percall.executor import VmBusyError
from runner.vmguest import STOP_TIMEOUT
from runner.vmhost import VmImageError
from runner.vmimage import PreparedImage, prepare_image

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    from microsandbox import MountConfig

# One tag for the pixi guest tarball, whatever its own image name.
GUEST_LOADED_TAG = "pypsa-app-vm:loaded"

# Read back by the transport's reattach sweep.
LABEL_KIND = "pypsa-app.kind"
LABEL_JOB = "pypsa-app.job"
LABEL_WORKDIR = "pypsa-app.workdir"
KIND_RUN = "run"
KIND_CALL = "call"

LIVE_STATUSES = (SandboxStatus.STARTING, SandboxStatus.RUNNING)

_BUSY_DETAIL = "All VM slots are busy, retry in a moment"
_POLL_INTERVAL = 0.5


class VmConfigError(RuntimeError):
    """A VM launch's own configuration is incomplete, never an SDK failure."""


@dataclass(frozen=True)
class VmSpec:
    """The per-job-class shape of one `create_vm` call."""

    image: PreparedImage
    cpus: int
    memory_mib: int
    rootfs_mib: int
    network: Network
    env: dict[str, str]


async def create_vm(  # noqa: PLR0913 one call site fanning out every Sandbox.create knob its two callers vary
    name: str,
    spec: VmSpec,
    *,
    workdir: str,
    volumes: dict[str, MountConfig],
    ephemeral: bool,
    max_duration: float | None,
    detached: bool = False,
    labels: dict[str, str] | None = None,
    idle_timeout: float | None = None,
) -> Sandbox:
    """Create a job VM with the shared launch knobs, `MicrosandboxError` propagating."""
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


async def live_vm_names() -> set[str]:
    """Names of the live (`STARTING` or `RUNNING`) VMs of either kind."""
    names: set[str] = set()
    for kind in (KIND_RUN, KIND_CALL):
        cursor: str | None = None
        while True:
            page = await Sandbox.list_with(cursor=cursor, labels={LABEL_KIND: kind})
            names.update(h.name for h in page.sandboxes if h.status in LIVE_STATUSES)
            cursor = page.next_cursor
            if cursor is None:
                break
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

    def slot(self, name: str, *, wait: float) -> AbstractAsyncContextManager[None]:
        """Hold a slot for VM `name`, raising `VmBusyError` after `wait` seconds."""
        return self._slot(name, wait)

    @asynccontextmanager
    async def _slot(self, name: str, wait: float) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            async with self._lock:
                others = (await live_vm_names() | self._reserved.keys()) - {name}
                if len(others) < self.max_vms:
                    self._reserved[name] = self._reserved.get(name, 0) + 1
                    break
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise VmBusyError(_BUSY_DETAIL)
            await asyncio.sleep(min(_POLL_INTERVAL, remaining))
        try:
            yield
        finally:
            self._reserved[name] -= 1
            if self._reserved[name] == 0:
                del self._reserved[name]


async def boot_probe(
    image: PreparedImage, *, rootfs_mib: int, cpus: int = 1, memory_mib: int = 512
) -> PreparedImage:
    """Boot `image` in a throwaway VM, returning it with its digest."""
    probe_name = f"boot-probe-{uuid4().hex[:12]}"
    try:
        probe = await Sandbox.create(
            probe_name,
            image=Image.oci(image.ref, root_disk=RootDisk.managed(rootfs_mib)),
            cpus=cpus,
            memory=memory_mib,
            network=Network.none(),
            ephemeral=True,
            pull_policy=image.pull_policy,
        )
        try:
            await probe.exec("/bin/sh", ["-c", "true"])
        finally:
            await probe.destroy(force=True, timeout=STOP_TIMEOUT)
        digest = image.digest
        if digest is None:
            digest = (await Image.get(image.ref)).manifest_digest
    except MicrosandboxError as e:
        msg = f"guest image {image.ref} could not be booted: {type(e).__name__}"
        raise VmImageError(msg) from e
    return PreparedImage(ref=image.ref, pull_policy=image.pull_policy, digest=digest)


async def prepare_guest(
    image_setting: str,
    *,
    loaded_tag: str,
    rootfs_mib: int,
    cpus: int = 1,
    memory_mib: int = 512,
) -> PreparedImage:
    """Resolve `image_setting` and boot-probe it."""
    image = await prepare_image(image_setting, loaded_tag=loaded_tag)
    return await boot_probe(
        image, rootfs_mib=rootfs_mib, cpus=cpus, memory_mib=memory_mib
    )


def require_pixi_cache_dir(value: str | None) -> str:
    """`value`, raising `VmConfigError` when unset."""
    if value is None:
        msg = "pixi_cache_dir is required for the microvm runtime"
        raise VmConfigError(msg)
    return value


def make_app_dir_shadow(shadow_root: Path) -> Path:
    """Create and return `<shadow_root>/app_dir`, idempotently."""
    app_dir_shadow = shadow_root / "app_dir"
    app_dir_shadow.mkdir(parents=True, exist_ok=True)
    return app_dir_shadow
