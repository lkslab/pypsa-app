"""The one VM launch path: the only module under `src/runner/` that calls
`Sandbox.create`.

Both the run transport (`runner.transports.microvm`) and the agent's tool/
dry-run VMs (`runner.percall.vm`) go through `create_vm`, which bakes in
the knobs every launch shares (`SecurityProfile.RESTRICTED`, the guest
uid:gid mirroring the host process, a managed root disk, the pull policy the
image resolved under). Each caller supplies only what actually varies:
`VmSpec` (the image, its sizing, network and env) plus the per-call workdir,
volumes and lifecycle flags. `boot_probe` lives here too rather than in
`vmguest.py`, so both `Sandbox.create` calls (`create_vm`'s job-VM path and
`boot_probe`'s own minimal probe) stay in this one module; `vmguest.py` keeps
only the guest-environment vocabulary (env dicts, mount constructors,
constants) both callers compose their own mount tables from.

`microsandbox` is imported eagerly here, as in `vmguest.py` and
`transports/microvm.py`, since every importer of this module already depends
on the `microvm` extra.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    Image,
    MicrosandboxError,
    Network,
    RootDisk,
    Sandbox,
    SecurityProfile,
)

from runner.vmguest import STOP_TIMEOUT
from runner.vmimage import PreparedImage, VmImageError, prepare_image

if TYPE_CHECKING:
    from pathlib import Path

    from microsandbox import MountConfig

# The one tarball tag for the pixi guest, shared by the run transport's
# `start()` and the agent's dry-run runner, so both reference the same tag
# regardless of the tarball's own image name.
GUEST_LOADED_TAG = "pypsa-app-vm:loaded"


class VmConfigError(RuntimeError):
    """A VM launch's own configuration is incomplete. The message names the
    missing setting; never a `microsandbox` SDK failure (that's
    `MicrosandboxError`, left to propagate uncaught)."""


@dataclass(frozen=True)
class VmSpec:
    """The per-job-class shape of one `create_vm` call: the image to boot and
    its sizing, network profile and guest environment. The knobs every
    launch shares regardless of job class (security, user, root disk, pull
    policy) are baked into `create_vm` itself, not carried here."""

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
    """The `Sandbox.create` call every job VM (a run or the agent's tool/
    dry-run VM) goes through; `boot_probe` below makes its own minimal probe
    call directly.

    Bakes in the knobs every launch shares: `SecurityProfile.RESTRICTED`, the
    guest uid:gid mirroring the host process, a managed root disk sized from
    `spec.rootfs_mib`, and the pull policy `spec.image` carries from its own
    resolution (`vmimage.prepare_image`). `MicrosandboxError` propagates
    uncaught; the agent's tool/dry-run VMs translate it to
    `VmStartError`, the run transport to `LaunchError`.
    """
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


async def boot_probe(
    image: PreparedImage, *, rootfs_mib: int, cpus: int = 1, memory_mib: int = 512
) -> PreparedImage:
    """Boot `image` in an ephemeral, network-less VM and run a no-op,
    proving the guest actually starts rather than just resolving.

    Returns `image`, its `digest` filled in from `Image.get(image.ref)` when
    `prepare_image` reported none (a registry ref not yet in the local store
    when it ran, this probe's own pull, under the same pull policy, just put
    it there). Any `MicrosandboxError` from create, exec or the digest lookup
    becomes a `VmImageError` naming `image.ref`.
    """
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
    """Resolve `image_setting` and boot-probe it in one call: `prepare_image`
    then `boot_probe`, the shape both the run transport's and the agent's
    `start()` need."""
    image = await prepare_image(image_setting, loaded_tag=loaded_tag)
    return await boot_probe(
        image, rootfs_mib=rootfs_mib, cpus=cpus, memory_mib=memory_mib
    )


def require_pixi_cache_dir(value: str | None) -> str:
    """`value`, guaranteed set, raising `VmConfigError` otherwise.

    The one pixi-cache-dir check shared by the run transport's and the
    agent's dry-run env/mount building, both of which require a pixi cache
    directory only for the `microvm` runtime. Each caller catches
    `VmConfigError` and translates it to its own domain error, naming its own
    setting.
    """
    if value is None:
        msg = "pixi_cache_dir is required for the microvm runtime"
        raise VmConfigError(msg)
    return value


def make_app_dir_shadow(shadow_root: Path) -> Path:
    """Create and return `<shadow_root>/app_dir`, the throwaway scratch every
    caller's `app_dir_shadow_mount` binds over a workdir's `.pypsa-app`.

    Idempotent (`parents=True, exist_ok=True`): a per-call `mkdtemp` (the
    agent's tool/dry-run VMs) never collides, and a per-job fixed path
    reused across a run's lifecycle (the run transport) just gets its
    directory back. Which shape `shadow_root` itself is stays caller policy.
    """
    app_dir_shadow = shadow_root / "app_dir"
    app_dir_shadow.mkdir(parents=True, exist_ok=True)
    return app_dir_shadow
