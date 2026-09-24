"""Parses `BACKENDS_FILE` (backends.yaml) into typed backend specs.

Pure parsing only: `Settings.backends_file_path` names the file, this module
turns its contents into `BackendSpec` instances. Nothing here talks to the
database; Task 2 wires `load_backends_file`'s output into `sync_backends`.
"""

import logging
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from pypsa_app.backend.errors import DomainError

logger = logging.getLogger(__name__)

# The name Settings.mode=local and the lifespan's own sync reserve for the
# in-process sentinel backend; a file entry can never claim it.
RESERVED_LOCAL_NAME = "local"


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

    Fields are declared only in this phase: nothing interprets them yet, no
    env-reference expansion (#120).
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


class LocalBackendSpec(BaseModel):
    """The in-process sentinel backend.

    Never accepted from the file (`load_backends_file` rejects the name and
    parses no `type: local` entry); it exists so the lifespan can hand this
    sentinel to the same sync function that upserts file-configured backends.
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
