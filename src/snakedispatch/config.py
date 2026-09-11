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
from pydantic import BaseModel, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

CONFIG_PATH_ENV_VAR = "SNAKEDISPATCH_CONFIG"
DEFAULT_CONFIG_PATH = "./config.yaml"


class SSHSettings(BaseModel):
    """Connection parameters for the SSH transport."""

    host: str
    user: str
    key_path: str = "~/.ssh/id_rsa"
    proxy_jump: str | None = None
    command_timeout: float = 120.0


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

    transport: Literal["local", "ssh"] = "local"
    pixi_path: str = "pixi"
    default_snakemake_args: list[str] = []
    launch_timeout: float = 10.0
    ssh: SSHSettings | None = None
    cache_dir: str | None = None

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
    def _require_cache_dir_absolute(self) -> LauncherConfig:
        if (
            self.cache_dir is not None
            and not PurePosixPath(self.cache_dir).is_absolute()
        ):
            msg = "cache_dir must be an absolute path"
            raise ValueError(msg)
        return self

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
