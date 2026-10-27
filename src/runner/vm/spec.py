"""The one sizing table, what each of the four job classes boots.

The call seam's `runner.percall.executor.JobClass` is the three-valued subset.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from microsandbox import HttpConfig, Network, NetworkProfile

from runner.vm.mounts import guest_env, run_env, tool_env

if TYPE_CHECKING:
    from runner.exechost.settings import VmSettings
    from runner.vm.image import PreparedImage

JobClass = Literal["tool", "dryrun", "install", "run"]


@dataclass(frozen=True)
class VmSpec:
    """The per-job-class shape of one VM: image, sizing, network and env."""

    image: PreparedImage
    cpus: int
    memory_mib: int
    rootfs_mib: int
    network: Network
    env: dict[str, str]


def public_network() -> Network:
    """Egress to the public internet only, for the install, dry-run and run
    VMs. The SDK answers a denied HTTP connection with its own denial page by
    default, so a probe of a private address would see a response; turning
    that off keeps every denied destination a failed connection.
    """
    return Network(
        policy=Network.from_profiles(NetworkProfile.PUBLIC).policy,
        http=HttpConfig(deny_response=False),
    )


def vm_spec(
    settings: VmSettings, job_class: JobClass, image: PreparedImage, *, max_vms: int
) -> VmSpec:
    """The `VmSpec` of `job_class`, the same `image` with its own sizing, network and
    env."""
    if job_class == "tool":
        return VmSpec(
            image=image,
            cpus=settings.tool_cpus,
            memory_mib=settings.tool_memory_mib,
            rootfs_mib=settings.tool_rootfs_mib,
            network=Network.none(),
            env=tool_env(),
        )
    if job_class == "dryrun":
        return VmSpec(
            image=image,
            cpus=settings.dryrun_cpus,
            memory_mib=settings.dryrun_memory_mib,
            rootfs_mib=settings.dryrun_rootfs_mib,
            network=public_network(),
            env=guest_env(),
        )
    if job_class == "install":
        return VmSpec(
            image=image,
            cpus=settings.install_cpus,
            memory_mib=settings.install_memory_mib,
            rootfs_mib=settings.install_rootfs_mib,
            network=public_network(),
            env=guest_env(),
        )
    return VmSpec(
        image=image,
        cpus=settings.resolved_run_cpus,
        memory_mib=settings.resolved_run_memory_mib(max_vms),
        rootfs_mib=settings.run_rootfs_mib,
        network=public_network(),
        env=run_env(settings),
    )
