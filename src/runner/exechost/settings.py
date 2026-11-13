"""The exec host's own environment configuration.

`ExecHostSettings` is `EXEC_HOST_`-prefixed apart from `runtime`, which is
`EXEC_RUNTIME`. `VmSettings` is the `VM_*` surface, read only here.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from runner.caching import SNAKEMAKE_CACHE_DIRNAME
from runner.config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.models import vm_headroom_mib
from runner.pixi import PixiLayout
from runner.vm.host import host_cpu_count, host_memory_mib

_CATEGORY = "Exec host"
_VM_CATEGORY = "VM host"

# Cache-dir-shaped fields: each must be an absolute path when set.
_CACHE_DIR_FIELDS = ("cache_dir", "store_dir", "pixi_dir", "download_cache_dir")


class VmSettings(BaseSettings):
    """The exec host's `VM_*` surface: image, sizing per job class, shared caches.

    `cache_dir` here is the raw `VM_CACHE_DIR` override, `RunnerConfig.cache_dir` is
    the resolved value every caller uses.
    """

    model_config = SettingsConfigDict(
        env_prefix="VM_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    image: str | None = Field(
        default=None,
        description=(
            "Guest image booted for every microvm job class - a snakemake "
            "dry-run, a real run, and the assistant's tool-call VM - a "
            "tarball path or a registry reference. Required wherever a "
            "microvm runtime boots any of them."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    pixi_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to the pixi directory: `cache` holds the package "
            "cache shared across every VM, `envs` the one installed "
            "environment per lock hash. Required wherever a microvm runtime "
            "is configured."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each environment install VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each environment install VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each environment install VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_timeout: int = Field(
        default=1800,
        ge=60,
        description=(
            "Seconds an environment install may take. Callers waiting on "
            "another install give up 60 seconds after this."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    download_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared download cache, mounted into every VM."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    store_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to the run-files store volume, the root the tool VM "
            "sees a per-project view of beside the Snakemake cache. Required "
            "under `EXEC_RUNTIME=microvm`, the exec host refuses to start without it."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared between-workflow output "
            "cache and local storage prefix (runner.caching's layout). "
            "Unset resolves to the app's own default cache root."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    cache_quota_mib: int = Field(
        default=512000,
        ge=1,
        description="Quota in MiB for a VM's shared cache bind mounts.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    workdir_quota_mib: int = Field(
        default=204800,
        ge=1,
        description="Quota in MiB for a VM's workdir bind mount.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    tool_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each tool-call VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    tool_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each tool-call VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    tool_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each tool-call VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    dryrun_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each dry-run VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    dryrun_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each dry-run VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    dryrun_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each dry-run VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_cpus: int | None = Field(
        default=None,
        ge=1,
        description=(
            "vCPUs for a run VM. Unset resolves to the host's core count "
            "minus one (see resolved_run_cpus)."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_memory_mib: int | None = Field(
        default=None,
        ge=1024,
        description=(
            "Memory in MiB for a run VM. Unset resolves to the host's "
            "memory minus headroom for the caller's concurrent-VM cap (see "
            "resolved_run_memory_mib)."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_rootfs_mib: int = Field(
        default=8192,
        description="Root filesystem size in MiB for a run VM's guest disk.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_env: dict[str, str] = Field(
        default={},
        description=(
            "Extra environment variables for every run VM, e.g. a solver "
            "license path. Never overrides the guest's own keys."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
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
    def pixi_layout(self) -> PixiLayout | None:
        """The pixi layout, `None` when `pixi_dir` is unset."""
        if self.pixi_dir is not None:
            return PixiLayout.from_root(self.pixi_dir)
        return None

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


class ExecHostSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EXEC_HOST_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    runtime: Literal["disabled", "unsafe-process", "microvm"] = Field(
        default="disabled",
        validation_alias="EXEC_RUNTIME",
        description=(
            "Runtime the exec host runs jobs and tool calls under: microvm "
            "confines each to a libkrun microVM, unsafe-process runs them "
            "unconfined on the host, disabled serves no tool calls."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    secret: str = Field(
        min_length=16,
        description="Bearer secret every exec-host request except /health carries.",
        json_schema_extra={"category": _CATEGORY},
    )
    projects_root: str = Field(
        description="Absolute path to the projects directory the exec host serves.",
        json_schema_extra={"category": _CATEGORY},
    )
    max_vms: int = Field(
        default=4,
        ge=1,
        description="Cap on concurrently live run and call VMs together.",
        json_schema_extra={"category": _CATEGORY},
    )
    busy_wait: float = Field(
        default=30.0,
        ge=0,
        description="Seconds a tool call waits for a free VM slot before a 503.",
        json_schema_extra={"category": _CATEGORY},
    )
    pixi_path: str = Field(
        default="pixi",
        description="Path to the `pixi` binary.",
        json_schema_extra={"category": _CATEGORY},
    )
    launch_timeout: float = Field(
        default=10.0,
        gt=0,
        description=(
            "Seconds a launched run counts as queued while its pid file "
            "may still appear."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    host: str = Field(
        default="0.0.0.0",  # noqa: S104 the exec host listens on the private network
        description="Interface the exec host binds.",
        json_schema_extra={"category": _CATEGORY},
    )
    port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        description="Port the exec host binds.",
        json_schema_extra={"category": _CATEGORY},
    )

    @field_validator("projects_root")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not PurePosixPath(value).is_absolute():
            msg = "EXEC_HOST_PROJECTS_ROOT must be an absolute path"
            raise ValueError(msg)
        return value

    def runner_config(self, vm: VmSettings) -> RunnerConfig:
        """The `RunnerConfig` for this host."""
        return RunnerConfig(
            local_runtime=self.runtime,
            default_snakemake_args=list(DEFAULT_SNAKEMAKE_ARGS),
            pixi_path=self.pixi_path,
            launch_timeout=self.launch_timeout,
            cache_dir=vm.cache_dir or f"{self.projects_root}/{SNAKEMAKE_CACHE_DIRNAME}",
            pixi=vm.pixi_layout or PixiLayout.from_root(f"{self.projects_root}/.pixi"),
            install_timeout=vm.install_timeout,
        )
