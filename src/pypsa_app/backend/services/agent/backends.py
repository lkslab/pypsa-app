"""Register a `slurm-ssh` backend from an ssh alias, behind the chat `add_backend` tool.

Local mode only. Probes the alias with this process's own ssh (`health()`,
ssh plus `sinfo`), reports the Snakemake profile, appends one flow-style
entry to `data_dir/backends.yaml`, validates the candidate with the
backends-file loader before replacing the file atomically, then re-runs
the configured-backends sync so the backend is live without a restart.
"""

import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.runs.backend_registry import (
    BackendRegistry,
    load_configured_backends,
)
from pypsa_app.backend.services.runs.backends_file import (
    DEFAULT_REMOTE_ROOT,
    RESERVED_LOCAL_NAME,
    BackendsFileError,
    SlurmSshBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.services.runs.compute.slurm_ssh import SlurmSshComputeBackend
from pypsa_app.backend.settings import settings

__all__ = ["AddBackendResult", "BackendRegistrationError", "add_backend"]

logger = logging.getLogger(__name__)

_PROFILE_PROBLEM = 422
_ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)- ", re.MULTILINE)


class BackendRegistrationError(DomainError):
    """A refusal to register a backend from chat. `status_code` set per instance."""


@dataclass(frozen=True)
class AddBackendResult:
    name: str
    entry: str
    profile_found: bool
    profile_hint: str | None


def add_backend(
    db: Session,
    registry: BackendRegistry,
    *,
    alias: str,
    name: str | None = None,
    remote_root: str | None = None,
) -> AddBackendResult:
    """Probe `alias` and, when ssh and Slurm answer, append it to the backends file.

    Refuses (nothing written) with 403 in server mode, 422 on a bad name or
    `remote_root`, 409 on a name the file already holds or a file the entry
    cannot be appended to, and 400 when ssh or `sinfo` fails, carrying their
    own message. A missing or invalid Snakemake profile never blocks, it is
    reported through `profile_hint`.
    """
    if not settings.is_local:
        msg = (
            "Backends are operator-owned in server mode; "
            "edit the mounted backends file instead."
        )
        raise BackendRegistrationError(msg, status_code=403)

    name = name or alias
    try:
        spec = SlurmSshBackendSpec(
            name=name,
            type="slurm-ssh",
            host=alias,
            remote_root=remote_root or DEFAULT_REMOTE_ROOT,
        )
    except ValidationError as exc:
        raise BackendRegistrationError(str(exc), status_code=422) from exc

    path = settings.backends_file_path
    existing = {s.name for s in load_backends_file(path)} | {RESERVED_LOCAL_NAME}
    if name in existing:
        msg = (
            f"A backend named {name!r} already exists in backends.yaml; "
            "pass another name."
        )
        raise BackendRegistrationError(msg, status_code=409)

    backend = SlurmSshComputeBackend.from_spec(spec)
    health = backend.health()
    if health.status != "ok":
        step = f"ssh {alias}" if not health.transport else f"sinfo on {alias}"
        msg = f"{step} failed: {health.detail}"
        raise BackendRegistrationError(msg, status_code=400)

    profile_hint: str | None = None
    try:
        backend.resolve_profile()
    except ComputeError as exc:
        if exc.status_code != _PROFILE_PROBLEM:
            raise
        profile_hint = exc.detail

    entry: dict[str, str] = {"name": name, "type": "slurm-ssh", "host": alias}
    if remote_root is not None:
        entry["remote_root"] = remote_root
    line = (
        "- "
        + yaml.safe_dump(
            entry, default_flow_style=True, sort_keys=False, width=float("inf")
        ).strip()
    )
    _append_entry(path, line)

    load_configured_backends(db, registry)
    logger.info("Registered backend %s from chat", name, extra={"backend": name})
    return AddBackendResult(
        name=name,
        entry=line,
        profile_found=profile_hint is None,
        profile_hint=profile_hint,
    )


def _append_entry(path: Path, line: str) -> None:
    """Append `line` to the file's list, validated through the loader before the swap.

    Only bytes are appended, so existing text and comments survive as they
    are. The line takes the indentation of the file's first existing item.
    """
    # ponytail: append-only; a file whose list is not block-style (`backends: []`)
    # refuses instead of being rewritten
    if path.exists():
        text = path.read_text()
        if text and not text.endswith("\n"):
            text += "\n"
        match = _ITEM_RE.search(text)
        indent = match.group("indent") if match else ""
        candidate = f"{text}{indent}{line}\n"
    else:
        candidate = f"backends:\n{line}\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(candidate)
        try:
            load_backends_file(tmp)
        except BackendsFileError as exc:
            detail = exc.detail.replace(str(tmp), "backends.yaml")
            msg = f"backends.yaml could not take the new entry: {detail}"
            raise BackendRegistrationError(msg, status_code=409) from exc
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
