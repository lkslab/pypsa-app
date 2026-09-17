"""The launcher's one settings class, env over YAML, env always wins.

`LauncherConfig` is a `pydantic-settings` model read from
`SNAKEDISPATCH_*` environment variables. `load_config` additionally accepts a
YAML file (for values operators would rather commit than export as env vars)
and wires it in as the lowest-priority source, so an env var always beats the
same key in YAML.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from snakedispatch.models import (
    Runtime,
    vm_headroom_mib,
)
from snakedispatch.vmhost import host_cpu_count, host_memory_mib

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

CONFIG_PATH_ENV_VAR = "SNAKEDISPATCH_CONFIG"
DEFAULT_CONFIG_PATH = "./config.yaml"


class SSHSettings(BaseModel):
    """Connection parameters for the SSH transport."""

    host: str = Field(description="Hostname or IP of the HPC head node.")
    user: str = Field(description="SSH username on the HPC head node.")
    key_path: str = Field(
        default="~/.ssh/id_rsa", description="Path to the SSH private key."
    )
    proxy_jump: str | None = Field(
        default=None, description="Optional `ssh -J` jump host."
    )
    command_timeout: float = Field(
        default=120.0, description="Timeout in seconds for a single SSH command."
    )


class _YamlSettingsSource(PydanticBaseSettingsSource):
    """Hands back a pre-loaded YAML mapping as a settings source.

    Parsing and the unknown-key check happen once in `load_config`, before
    this source is built, so this class does nothing but replay that dict.
    """

    def __init__(self, settings_cls: type[BaseSettings], data: dict[str, Any]) -> None:
        super().__init__(settings_cls)
        self._data = data

    def get_field_value(
        self,
        field: FieldInfo,  # noqa: ARG002 required by the abstract base, unused: __call__ does the work
        field_name: str,  # noqa: ARG002 required by the abstract base, unused: __call__ does the work
    ) -> tuple[Any, str, bool]:
        return None, "", False

    def __call__(self) -> dict[str, Any]:
        return dict(self._data)


class LauncherConfig(BaseSettings):
    """The launcher's whole configuration surface, read from `SNAKEDISPATCH_*` vars."""

    model_config = SettingsConfigDict(
        env_prefix="SNAKEDISPATCH_",
        env_nested_delimiter="__",
    )

    transport: Literal["process", "ssh"] = Field(
        default="process",
        description=(
            "Where a run's commands actually execute: 'process' runs them as a "
            "subprocess of this launcher, 'ssh' runs them on a remote HPC head "
            "node over SSH (see `ssh`)."
        ),
    )
    local_runtime: Runtime = Field(
        default="disabled",
        description=(
            "The sandbox a 'process'-transport run executes under: 'disabled' "
            "refuses to launch runs at all, 'unsafe-process' runs them "
            "unsandboxed on this machine, 'microvm' (not yet available) would "
            "run them in an ephemeral microVM. Ignored when transport is 'ssh', "
            "where it must stay 'disabled'."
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
    ssh: SSHSettings | None = Field(
        default=None,
        description="Connection parameters, required when transport is 'ssh'.",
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
        description="Maximum number of run VMs this launcher may hold open at once.",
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

    # Set for the duration of one `load_config` call, so
    # `settings_customise_sources` (a classmethod, with no instance to read
    # per-call data from) can pick up that call's parsed YAML. Loading
    # config happens once at startup, never concurrently, so this is safe.
    _yaml_data: ClassVar[dict[str, Any]] = {}

    @model_validator(mode="after")
    def _require_ssh_for_ssh_transport(self) -> LauncherConfig:
        if self.transport == "ssh" and self.ssh is None:
            msg = "ssh settings are required when transport is 'ssh'"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_disabled_runtime_for_ssh_transport(self) -> LauncherConfig:
        if self.transport == "ssh" and self.local_runtime != "disabled":
            msg = "local_runtime must be 'disabled' when transport is 'ssh'"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_image_for_microvm_runtime(self) -> LauncherConfig:
        if self.local_runtime == "microvm" and self.image is None:
            msg = "image is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_pixi_cache_dir_for_microvm_runtime(self) -> LauncherConfig:
        if self.local_runtime == "microvm" and self.pixi_cache_dir is None:
            msg = "pixi_cache_dir is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_absolute_paths(self) -> LauncherConfig:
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

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Sources are listed highest-priority first. Appending the YAML
        # source last means every other source, including plain env vars,
        # overrides it.
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            file_secret_settings,
            _YamlSettingsSource(settings_cls, cls._yaml_data),
        )


def load_config(path: str | None = None) -> LauncherConfig:
    """Build a `LauncherConfig`, env vars over an optional YAML file.

    Reads YAML from `path`, or `$SNAKEDISPATCH_CONFIG`, or `./config.yaml`. A
    missing file is fine as long as the environment carries everything the
    config needs. Unknown YAML keys are rejected.
    """
    config_path = Path(path or os.environ.get(CONFIG_PATH_ENV_VAR, DEFAULT_CONFIG_PATH))
    yaml_data: dict[str, Any] = {}
    if config_path.is_file():
        loaded = yaml.safe_load(config_path.read_text()) or {}
        if not isinstance(loaded, dict):
            msg = f"Config file must contain a mapping: {config_path}"
            raise ValueError(msg)
        unknown = set(loaded) - set(LauncherConfig.model_fields)
        if unknown:
            msg = f"Unknown keys in config file: {sorted(unknown)}"
            raise ValueError(msg)
        yaml_data = loaded

    LauncherConfig._yaml_data = yaml_data  # noqa: SLF001 same-module wiring into settings_customise_sources, not external access
    try:
        return LauncherConfig()
    finally:
        LauncherConfig._yaml_data = {}  # noqa: SLF001 same-module wiring into settings_customise_sources, not external access
