"""The guest env dict, per-mount constructors, quota and git-dir constants,
and boot probe that make up the microVM guest environment shared by the run
transport and the agent sandbox.

Both `snakedispatch.transports.microvm` and `agent.sandbox` import from here
and compose their own mount tables out of these constructors, since which
paths get mounted, and under what guest path, is caller-specific. `microsandbox`
is imported eagerly here, as in `transports/microvm.py`, because both of this
module's importers already depend on the `sandbox` extra, unlike `vmimage.py`,
which stays import-light for settings and launcher modules loaded in every
install.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    HostPermissions,
    Image,
    MicrosandboxError,
    MountConfig,
    MountKind,
    Network,
    RootDisk,
    Sandbox,
)

from snakedispatch.vmimage import PreparedImage, VmImageError

if TYPE_CHECKING:
    from pathlib import Path

GUEST_HOME = "/home/appuser"

# Write quota for the throwaway scratch that shadows the app-owned state
# directory, small since it only needs to hide a directory name, never hold
# real content.
APP_DIR_SHADOW_QUOTA_MIB = 16

# Host-side name of a workflow checkout's git directory.
GIT_DIR = ".git"

# How long stop()/kill()/destroy() wait for a guest to shut down cleanly
# before the SDK gives up and forces it.
STOP_TIMEOUT = 30.0


def guest_env(pixi_cache_dir: str) -> dict[str, str]:
    """The whole guest environment for a pixi-backed VM (the run transport's
    run VM and the agent's dry-run runner). Nothing is inherited from the
    host process.
    """
    return {
        "HOME": GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PIXI_CACHE_DIR": pixi_cache_dir,
        "PYTHONUNBUFFERED": "1",
    }


def workdir_mount(host_path: str, quota_mib: int) -> MountConfig:
    """A read-write bind of `host_path` onto itself in the guest."""
    return MountConfig(
        kind=MountKind.BIND,
        bind=host_path,
        quota_mib=quota_mib,
        host_permissions=HostPermissions.MIRROR,
    )


def app_dir_shadow_mount(shadow_dir: Path) -> MountConfig:
    """A read-write, non-executable bind of a throwaway scratch dir over the
    app-owned state directory, hiding only a directory name from the guest,
    never holding real content.
    """
    return MountConfig(
        kind=MountKind.BIND,
        bind=str(shadow_dir),
        quota_mib=APP_DIR_SHADOW_QUOTA_MIB,
        noexec=True,
        nosuid=True,
        nodev=True,
        host_permissions=HostPermissions.MIRROR,
    )


def readonly_mount(host_path: str) -> MountConfig:
    """A read-only, non-executable bind of `host_path` onto itself in the
    guest (`.git`, a project's network records), so the guest may read but
    never write, execute or plant a device node there.
    """
    return MountConfig(
        kind=MountKind.BIND,
        bind=host_path,
        readonly=True,
        noexec=True,
        nosuid=True,
        nodev=True,
        host_permissions=HostPermissions.MIRROR,
    )


def cache_mount(
    host_path: str, quota_mib: int, *, readonly: bool = False
) -> MountConfig:
    """A quota'd bind of a shared cache directory (pixi, download, output)
    onto itself in the guest, `readonly` for a cache this VM only reads.
    """
    return MountConfig(
        kind=MountKind.BIND,
        bind=host_path,
        quota_mib=quota_mib,
        readonly=readonly,
        host_permissions=HostPermissions.MIRROR,
    )


async def boot_probe(
    image: PreparedImage, *, rootfs_mib: int, cpus: int = 1, memory_mib: int = 512
) -> PreparedImage:
    """Boot `image` in an ephemeral, network-less sandbox and run a no-op,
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
        msg = f"sandbox image {image.ref} could not be booted: {type(e).__name__}"
        raise VmImageError(msg) from e
    return PreparedImage(ref=image.ref, pull_policy=image.pull_policy, digest=digest)
