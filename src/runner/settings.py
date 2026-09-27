"""The one `VM_*` settings surface: every knob a microVM host needs, shared
by the three job classes that ever boot one (the assistant's tool-call
sandbox, its snakemake dry-run, and a real workflow run).

Owned by `runner` rather than duplicated per caller: the agent service reads
it alongside its own `AgentSettings` (`agent/main.py` builds both), and the
app's backend `Settings` reads it to enforce the local/server mode matrix and
the run worker's own microvm preflight (`runner_config_from_settings` folds
it into `RunnerConfig.vm`). `cache_dir` here is the raw `VM_CACHE_DIR`
override; `RunnerConfig.cache_dir` is the resolved value every caller
actually uses (see `runner.config`).
"""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from runner.models import vm_headroom_mib
from runner.vmhost import host_cpu_count, host_memory_mib

# Cache-dir-shaped fields: each must be an absolute path when set.
_CACHE_DIR_FIELDS = ("cache_dir", "pixi_cache_dir", "download_cache_dir")


class VmSettings(BaseSettings):
    """VM host configuration: image(s), sizing per job class, and the caches
    every microVM shares."""

    model_config = SettingsConfigDict(
        env_prefix="VM_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    image: str | None = Field(
        default=None,
        description=(
            "Guest image booted for a snakemake dry-run and for a real run, "
            "a tarball path or a registry reference. Required wherever a "
            "microvm runtime boots either job class."
        ),
    )
    tool_image: str | None = Field(
        default=None,
        description=(
            "Guest image for the assistant's tool-call sandbox, a tarball "
            "path or a registry reference. Transitional: a later change "
            "merges this into `image`. Required when AGENT_EXEC_RUNTIME is "
            "'microvm'."
        ),
    )
    pixi_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to the pixi package cache shared across every "
            "VM. Required wherever a microvm runtime is configured."
        ),
    )
    download_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared download cache, mounted into every VM."
        ),
    )
    cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared between-workflow output "
            "cache and local storage prefix (runner.caching's layout). "
            "Unset resolves to the app's own default cache root."
        ),
    )
    cache_quota_mib: int = Field(
        default=512000,
        ge=1,
        description="Quota in MiB for a VM's shared cache bind mounts.",
    )
    workdir_quota_mib: int = Field(
        default=204800,
        ge=1,
        description="Quota in MiB for a VM's workdir bind mount.",
    )
    tool_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each tool-call sandbox.",
    )
    tool_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each tool-call sandbox.",
    )
    tool_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each tool-call sandbox.",
    )
    dryrun_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each dry-run sandbox.",
    )
    dryrun_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each dry-run sandbox.",
    )
    dryrun_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each dry-run sandbox.",
    )
    run_cpus: int | None = Field(
        default=None,
        ge=1,
        description=(
            "vCPUs for a run VM. Unset resolves to the host's core count "
            "minus one (see resolved_run_cpus)."
        ),
    )
    run_memory_mib: int | None = Field(
        default=None,
        ge=1024,
        description=(
            "Memory in MiB for a run VM. Unset resolves to the host's "
            "memory minus headroom for the caller's concurrent-VM cap (see "
            "resolved_run_memory_mib)."
        ),
    )
    run_rootfs_mib: int = Field(
        default=8192,
        description="Root filesystem size in MiB for a run VM's guest disk.",
    )
    run_env: dict[str, str] = Field(
        default={},
        description=(
            "Extra environment variables for every run VM, e.g. a solver "
            "license path. Never overrides the guest's own keys."
        ),
    )

    @model_validator(mode="after")
    def _require_absolute_paths(self) -> VmSettings:
        for name in _CACHE_DIR_FIELDS:
            value = getattr(self, name)
            if value is not None and not PurePosixPath(value).is_absolute():
                msg = f"VM_{name.upper()} must be an absolute path"
                raise ValueError(msg)
        return self

    @property
    def resolved_run_cpus(self) -> int:
        """`run_cpus`, or the host's core count minus one when unset."""
        if self.run_cpus is not None:
            return self.run_cpus
        return max(1, host_cpu_count() - 1)

    def resolved_run_memory_mib(self, max_vms: int) -> int:
        """`run_memory_mib`, or the host's memory minus headroom for
        `max_vms` concurrent run VMs when unset."""
        if self.run_memory_mib is not None:
            return self.run_memory_mib
        return max(1024, host_memory_mib() - vm_headroom_mib(max_vms))
