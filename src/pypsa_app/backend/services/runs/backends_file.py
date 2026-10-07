"""Parses `BACKENDS_FILE` (backends.yaml) into typed backend specs.

Pure parsing only, nothing here talks to the database.
"""

import logging
import os
import re
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from pypsa_app.backend.errors import DomainError

logger = logging.getLogger(__name__)

# Reserved for the in-process local sentinel backend. A file entry can never
# claim it.
RESERVED_LOCAL_NAME = "local"

# Resolved against the login node's home at first use.
DEFAULT_REMOTE_ROOT = "~/pypsa-app"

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


def _expand_local_path(value: str | None) -> str | None:
    """`${NAME}` expansion plus a leading `~` on the app host."""
    if value is None:
        return None
    return str(Path(_expand_env_refs(value)).expanduser())


def _check_remote_path(field: str, value: str) -> str:
    """Accept an absolute or `~`-rooted remote path, `~` resolved host-side later."""
    if value == "~" or value.startswith(("/", "~/")):
        return value
    msg = f"{field} must be an absolute path or start with ~/, got {value!r}"
    raise ValueError(msg)


class BackendsFileError(DomainError):
    """The backends file is malformed. The detail names the file and entry."""

    status_code = 500


class SlurmSshBackendSpec(BaseModel):
    """A Slurm cluster reached over SSH.

    Only `host` is needed. `user`, `key_path` and `known_hosts` are
    optional and, when absent, ssh's own config decides. Every string field
    may reference `${NAME}` environment variables, expanded from
    `os.environ` once the file is parsed. `key_path` and `known_hosts` also
    expand a leading `~` on the app host. `remote_root` and `pixi_cache_dir`
    are remote paths, absolute or starting with `~`, the latter resolved
    against the login node's home at first use.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: Literal["slurm-ssh"]
    host: str
    user: str | None = None
    key_path: str | None = None
    known_hosts: str | None = None
    remote_root: str = DEFAULT_REMOTE_ROOT
    pixi_cache_dir: str | None = None
    profile: str = Field(default="slurm", min_length=1)
    snakemake_args: list[str] = Field(default_factory=list)
    pull_exclude: list[str] = Field(default_factory=list)
    # Workflow config a study submission on this backend starts from: the
    # facts of the cluster (its licensed solver, the cores and memory a
    # solve should ask for), layered over the model profile's own.
    config: dict[str, Any] = Field(default_factory=dict)
    # The backend a run lands on when the request names none, at most one.
    default: bool = False

    @model_validator(mode="after")
    def _expand_env_references(self) -> Self:
        self.host = _expand_env_refs(self.host)
        if self.user is not None:
            self.user = _expand_env_refs(self.user)
        self.key_path = _expand_local_path(self.key_path)
        self.known_hosts = _expand_local_path(self.known_hosts)
        self.remote_root = _check_remote_path(
            "remote_root", _expand_env_refs(self.remote_root)
        )
        if self.pixi_cache_dir is not None:
            self.pixi_cache_dir = _check_remote_path(
                "pixi_cache_dir", _expand_env_refs(self.pixi_cache_dir)
            )
        self.profile = _expand_env_refs(self.profile)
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


BackendSpec = SlurmSshBackendSpec | LocalBackendSpec

_ENTRY_MODELS: dict[str, type[SlurmSshBackendSpec]] = {
    "slurm-ssh": SlurmSshBackendSpec,
}


def _parse_entry(path: Path, index: int, raw: object) -> SlurmSshBackendSpec:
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


def load_backends_file(path: Path) -> list[SlurmSshBackendSpec]:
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

    specs: list[SlurmSshBackendSpec] = []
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

    defaults = [spec.name for spec in specs if spec.default]
    if len(defaults) > 1:
        msg = f"{path}: more than one entry marked default: {', '.join(defaults)}"
        raise BackendsFileError(msg)

    return specs


__all__ = [
    "DEFAULT_REMOTE_ROOT",
    "BackendSpec",
    "BackendsFileError",
    "LocalBackendSpec",
    "SlurmSshBackendSpec",
    "load_backends_file",
]
