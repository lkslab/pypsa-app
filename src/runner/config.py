"""runner's one config model.

`RunnerConfig` is a plain `pydantic.BaseModel`: the app builds one from its
own `Settings` fields (see `compute/local.py`'s `runner_config_from_settings`),
so the library carries no env or YAML loading of its own.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, Field, model_validator

from runner.models import (
    Runtime,
    vm_headroom_mib,
)
from runner.vmhost import host_cpu_count, host_memory_mib


class RunnerConfig(BaseModel):
    """runner's whole configuration surface."""

    local_runtime: Runtime = Field(
        default="disabled",
        description=(
            "The sandbox a run executes under: 'disabled' refuses to launch "
            "runs at all, 'unsafe-process' runs them unsandboxed on this "
            "machine, 'microvm' runs them in an ephemeral microVM."
        ),
    )
    pixi_path: str = Field(default="pixi", description="Path to the `pixi` binary.")
    default_snakemake_args: list[str] = Field(
        default=[],
        description="Snakemake CLI args prepended to every run's own args.",
    )
    launch_timeout: float = Field(
        default=10.0,
        description="Seconds to wait for a launched run's pid file to appear.",
    )
    cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared output cache and local "
            "storage prefix. Unset disables the shared cache."
        ),
    )
    image: str | None = Field(
        default=None,
        description=(
            "Run VM guest image, a tarball path or a registry reference. "
            "Required when local_runtime is 'microvm'."
        ),
    )
    vm_cpus: int | None = Field(
        default=None,
        ge=1,
        description=(
            "vCPUs for a run VM. Unset resolves to the host's core count "
            "minus one (see resolved_vm_cpus)."
        ),
    )
    vm_memory_mib: int | None = Field(
        default=None,
        ge=1024,
        description=(
            "Memory in MiB for a run VM. Unset resolves to the host's "
            "memory minus headroom for max_vms concurrent VMs (see "
            "resolved_vm_memory_mib)."
        ),
    )
    vm_rootfs_mib: int = Field(
        default=8192,
        description="Root filesystem size in MiB for a run VM's guest disk.",
    )
    workdir_quota_mib: int = Field(
        default=204800,
        description="Quota in MiB for a run VM's workdir bind mount.",
    )
    cache_quota_mib: int = Field(
        default=512000,
        description="Quota in MiB for a run VM's shared cache bind mount.",
    )
    max_vms: int = Field(
        default=1,
        ge=1,
        description="Maximum number of run VMs this backend may hold open at once.",
    )
    pixi_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to the pixi package cache shared across run VMs. "
            "Required when local_runtime is 'microvm'."
        ),
    )
    download_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared download cache, mounted "
            "into each run VM."
        ),
    )
    vm_env: dict[str, str] = Field(
        default={},
        description=(
            "Extra environment variables for every run VM, e.g. a solver "
            "license path. Never overrides the guest's own keys."
        ),
    )

    @model_validator(mode="after")
    def _reject_slurm_as_local_runtime(self) -> RunnerConfig:
        if self.local_runtime == "slurm":
            msg = (
                "local_runtime cannot be 'slurm': slurm-ssh is a compute "
                "backend, not a runner runtime"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_image_for_microvm_runtime(self) -> RunnerConfig:
        if self.local_runtime == "microvm" and self.image is None:
            msg = "image is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_pixi_cache_dir_for_microvm_runtime(self) -> RunnerConfig:
        if self.local_runtime == "microvm" and self.pixi_cache_dir is None:
            msg = "pixi_cache_dir is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_absolute_paths(self) -> RunnerConfig:
        for name in ("cache_dir", "pixi_cache_dir", "download_cache_dir"):
            value = getattr(self, name)
            if value is not None and not PurePosixPath(value).is_absolute():
                msg = f"{name} must be an absolute path"
                raise ValueError(msg)
        return self

    @property
    def resolved_vm_cpus(self) -> int:
        """`vm_cpus`, or the host's core count minus one when unset."""
        if self.vm_cpus is not None:
            return self.vm_cpus
        return max(1, host_cpu_count() - 1)

    @property
    def resolved_vm_memory_mib(self) -> int:
        """`vm_memory_mib`, or the host's memory minus headroom for `max_vms`
        concurrent VMs when unset.
        """
        if self.vm_memory_mib is not None:
            return self.vm_memory_mib
        return max(1024, host_memory_mib() - vm_headroom_mib(self.max_vms))
