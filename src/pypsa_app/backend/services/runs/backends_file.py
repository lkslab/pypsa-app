"""Parses `BACKENDS_FILE` (backends.yaml) into typed backend specs.

Pure parsing only, nothing here talks to the database.
"""

import logging
import os
import re
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from pypsa_app.backend.errors import DomainError

logger = logging.getLogger(__name__)

# Reserved for the in-process local sentinel backend. A file entry can never
# claim it.
RESERVED_LOCAL_NAME = "local"

_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_refs(value: str) -> str:
    """Expand every `${NAME}` in `value` from `os.environ`.

    Raises `ValueError` naming the first unset variable it hits.
    """

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        try:
            return os.environ[name]
        except KeyError:
            msg = f"references unset environment variable {name}"
            raise ValueError(msg) from None

    return _ENV_REF_RE.sub(_replace, value)


class BackendsFileError(DomainError):
    """The backends file is malformed. The detail names the file and entry."""

    status_code = 500


class LauncherBackendSpec(BaseModel):
    """A remote Snakedispatch launcher, reached over HTTP."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: Literal["launcher"]
    url: str

    @field_validator("url")
    @classmethod
    def _url_has_http_scheme(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            msg = "url must start with http:// or https://"
            raise ValueError(msg)
        return value


class SlurmSshBackendSpec(BaseModel):
    """A Slurm cluster reached over SSH.

    `host`, `user`, `key_path`, `known_hosts`, `remote_root`, `pixi_path`,
    `partition`, `account` and every element of `snakemake_args` and
    `pull_exclude` may reference `${NAME}` environment variables, expanded
    from `os.environ` once the file is parsed.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: Literal["slurm-ssh"]
    host: str
    user: str
    key_path: str
    known_hosts: str
    remote_root: str
    pixi_path: str = "pixi"
    snakemake_args: list[str] = Field(default_factory=list)
    partition: str | None = None
    account: str | None = None
    pull_exclude: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _expand_env_references(self) -> Self:
        self.host = _expand_env_refs(self.host)
        self.user = _expand_env_refs(self.user)
        self.key_path = _expand_env_refs(self.key_path)
        self.known_hosts = _expand_env_refs(self.known_hosts)
        self.remote_root = _expand_env_refs(self.remote_root)
        self.pixi_path = _expand_env_refs(self.pixi_path)
        if self.partition is not None:
            self.partition = _expand_env_refs(self.partition)
        if self.account is not None:
            self.account = _expand_env_refs(self.account)
        self.snakemake_args = [_expand_env_refs(arg) for arg in self.snakemake_args]
        self.pull_exclude = [_expand_env_refs(arg) for arg in self.pull_exclude]
        return self


class LocalBackendSpec(BaseModel):
    """The in-process sentinel backend.

    `load_backends_file` rejects the name, so it never comes from the file.
    It exists so the lifespan can hand this sentinel to the same sync
    function that upserts file-configured backends.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = RESERVED_LOCAL_NAME
    type: Literal["local"] = "local"


BackendSpec = LauncherBackendSpec | SlurmSshBackendSpec | LocalBackendSpec

_ENTRY_MODELS: dict[str, type[LauncherBackendSpec] | type[SlurmSshBackendSpec]] = {
    "launcher": LauncherBackendSpec,
    "slurm-ssh": SlurmSshBackendSpec,
}


def _parse_entry(
    path: Path, index: int, raw: object
) -> LauncherBackendSpec | SlurmSshBackendSpec:
    if not isinstance(raw, dict):
        msg = f"{path}: entry {index} must be a mapping"
        raise BackendsFileError(msg)

    entry_type = raw.get("type")
    model = _ENTRY_MODELS.get(entry_type) if isinstance(entry_type, str) else None
    if model is None:
        name = raw.get("name", "?")
        msg = f"{path}: entry {index} ({name!r}) has unknown type {entry_type!r}"
        raise BackendsFileError(msg)

    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        msg = f"{path}: entry {index} ({raw.get('name', '?')!r}) is invalid: {exc}"
        raise BackendsFileError(msg) from exc


def load_backends_file(
    path: Path,
) -> list[LauncherBackendSpec | SlurmSshBackendSpec]:
    """Parse `path` into backend specs. A missing file is not an error.

    Raises `BackendsFileError` for a document that is not a mapping, a
    missing `backends` key, an unknown `type`, an unknown field, a duplicate
    `name`, or the reserved name `local`.
    """
    if not path.exists():
        logger.info("Backends file %s not found, no backends configured", path)
        return []

    try:
        doc = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        msg = f"{path}: invalid YAML ({exc})"
        raise BackendsFileError(msg) from exc

    if not isinstance(doc, dict):
        msg = f"{path}: must be a mapping with a top-level 'backends' key"
        raise BackendsFileError(msg)
    if "backends" not in doc:
        msg = f"{path}: missing top-level 'backends' key"
        raise BackendsFileError(msg)

    raw_entries = doc["backends"]
    if not isinstance(raw_entries, list):
        msg = f"{path}: 'backends' must be a list"
        raise BackendsFileError(msg)

    specs: list[LauncherBackendSpec | SlurmSshBackendSpec] = []
    seen_names: set[str] = set()
    for index, raw in enumerate(raw_entries):
        spec = _parse_entry(path, index, raw)

        if spec.name == RESERVED_LOCAL_NAME:
            msg = f"{path}: entry {index} uses the reserved name 'local'"
            raise BackendsFileError(msg)
        if spec.name in seen_names:
            msg = f"{path}: duplicate backend name {spec.name!r}"
            raise BackendsFileError(msg)
        seen_names.add(spec.name)
        specs.append(spec)

    return specs


__all__ = [
    "BackendSpec",
    "BackendsFileError",
    "LauncherBackendSpec",
    "LocalBackendSpec",
    "SlurmSshBackendSpec",
    "load_backends_file",
]
