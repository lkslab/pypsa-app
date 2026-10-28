"""Guest image resolution and the boot probe, over the microsandbox SDK.

`prepare_image` resolves the configured setting, `boot_probe` boots it once
in a throwaway VM, and `prepare_guest` is the two together, what `VmHost.start`
runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from microsandbox import (
    Image,
    ImageNotFoundError,
    MicrosandboxError,
    Network,
    PullPolicy,
    RootDisk,
    Sandbox,
)

from runner.errors import VmImageError
from runner.vm.mounts import STOP_TIMEOUT

# The boot probe's own sizing, the smallest guest that still runs `true`.
PROBE_CPUS = 1
PROBE_MEMORY_MIB = 512


@dataclass(frozen=True)
class PreparedImage:
    """A resolved guest image's reference, pull policy and manifest digest."""

    ref: str
    pull_policy: PullPolicy
    digest: str | None


async def prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
    """Resolve `setting` (a tarball path or a registry reference) to a `PreparedImage`.

    A tarball loads under `loaded_tag`, so every later boot names the same image.
    A registry reference not yet in the store has no digest until the boot probe
    pulls it.
    """
    if Path(setting).is_file():  # noqa: ASYNC240 single cheap local-FS stat
        ref = loaded_tag
        pull_policy = PullPolicy.NEVER
        try:
            await Image.load(setting, tag=loaded_tag)
            digest = (await Image.get(ref)).manifest_digest
        except MicrosandboxError as e:
            msg = f"guest image {setting} could not be loaded: {type(e).__name__}"
            raise VmImageError(msg) from e
    else:
        ref = setting
        pull_policy = PullPolicy.IF_MISSING
        try:
            digest = (await Image.get(ref)).manifest_digest
        except ImageNotFoundError:
            # Not pulled yet, the boot probe pulls it.
            digest = None
        except MicrosandboxError as e:
            msg = f"guest image {setting} could not be loaded: {type(e).__name__}"
            raise VmImageError(msg) from e

    return PreparedImage(ref=ref, pull_policy=pull_policy, digest=digest)


async def boot_probe(
    image: PreparedImage,
    *,
    rootfs_mib: int,
    cpus: int = PROBE_CPUS,
    memory_mib: int = PROBE_MEMORY_MIB,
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
    setting: str,
    *,
    loaded_tag: str,
    rootfs_mib: int,
    cpus: int = PROBE_CPUS,
    memory_mib: int = PROBE_MEMORY_MIB,
) -> PreparedImage:
    """Resolve `setting` and boot-probe it."""
    image = await prepare_image(setting, loaded_tag=loaded_tag)
    return await boot_probe(
        image, rootfs_mib=rootfs_mib, cpus=cpus, memory_mib=memory_mib
    )
