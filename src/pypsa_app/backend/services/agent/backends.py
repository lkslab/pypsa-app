"""Register a `slurm-ssh` backend from an ssh alias, behind the chat `add_backend` tool.

Local mode only. The probe runs with this process's own ssh, so in local mode
it behaves like the user's terminal.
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

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.runs.backend_sync import load_configured_backends
from pypsa_app.backend.services.runs.backends_file import (
    DEFAULT_REMOTE_ROOT,
    RESERVED_LOCAL_NAME,
    SlurmSshBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.services.runs.compute import (
    ProfileError,
    resolve_profile,
    slurm_transport,
)
from pypsa_app.backend.services.runs.compute.adapter import slurm_backend
from pypsa_app.backend.settings import settings

__all__ = ["AddBackendResult", "add_backend"]

logger = logging.getLogger(__name__)

_ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)- ", re.MULTILINE)


@dataclass(frozen=True)
class AddBackendResult:
    name: str
    entry: str
    profile_found: bool
    profile_hint: str | None


async def add_backend(
    db: Session,
    access: Access,
    *,
    alias: str,
    name: str | None = None,
    remote_root: str | None = None,
) -> AddBackendResult:
    """Probe `alias` and, when ssh and Slurm answer, append it to the backends file.

    Every refusal writes nothing. 403 server mode, 422 bad arguments or a
    failed probe, 409 a taken name, a malformed file or a file the entry
    cannot be appended to.
    """
    require(access, ProjectRole.EDITOR)
    if not settings.backends_editable:
        msg = (
            "Backends are operator-owned in server mode; "
            "edit the mounted backends file instead."
        )
        raise ForbiddenError(msg)

    name = name or alias
    remote_root = remote_root or None
    try:
        spec = SlurmSshBackendSpec(
            name=name,
            type="slurm-ssh",
            host=alias,
            remote_root=remote_root or DEFAULT_REMOTE_ROOT,
        )
    except ValidationError as exc:
        raise UnprocessableError(str(exc)) from exc

    path = settings.backends_file_path
    try:
        existing = {s.name for s in load_backends_file(path)} | {RESERVED_LOCAL_NAME}
    except UnavailableError as exc:
        detail = exc.detail.replace(str(path), "backends.yaml")
        raise ConflictError(detail) from exc
    if name in existing:
        msg = (
            f"A backend named {name!r} already exists in backends.yaml; "
            "pass another name."
        )
        raise ConflictError(msg)

    transport = slurm_transport(spec)
    backend = slurm_backend(transport, spec)
    health = await backend.health()
    if health.status != "ok":
        # The transport's probe answers one detail for ssh and for sinfo alike.
        msg = f"ssh or sinfo on {alias} failed: {health.detail}"
        raise UnprocessableError(msg)

    profile_hint: str | None = None
    try:
        await resolve_profile(transport)
    except ProfileError as exc:
        profile_hint = str(exc)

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

    load_configured_backends(db)
    logger.info("Registered backend %s from chat", name, extra={"backend": name})
    return AddBackendResult(
        name=name,
        entry=line,
        profile_found=profile_hint is None,
        profile_hint=profile_hint,
    )


def _append_entry(path: Path, line: str) -> None:
    """Append `line` to the file's list, validated through the loader before the swap.

    Only bytes are appended, so the user's comments and entries survive untouched.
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
        except UnavailableError as exc:
            detail = exc.detail.replace(str(tmp), "backends.yaml")
            msg = f"backends.yaml could not take the new entry: {detail}"
            raise ConflictError(msg) from exc
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
