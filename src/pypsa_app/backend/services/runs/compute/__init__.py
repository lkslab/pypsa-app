"""`ComputeBackend` is the seam between run orchestration and where a job runs.

The protocol's vocabulary is runner's own pydantic models
(`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal,
so a caller (the run flow, later phases) speaks one language regardless of
which adapter answers: `services/runs/compute/local.py`'s `LocalComputeBackend`
wraps `runner.backend.ShellBackend` in-process, over whichever runtime
the app's `RUN_*` settings name, with a `Mirror` (`compute/mirror.py`) for
the workdir's path and output verbs, for the `local` sentinel backend in either
deployment mode. `services/runs/compute/slurm_ssh.py`'s `SlurmSshComputeBackend`
drives a Slurm cluster over SSH for a `slurm-ssh` backend. `compute_backend_for`
is the one place a `ComputeBackendRow` becomes one or the other.
"""

from __future__ import annotations

import posixpath
from pathlib import PurePath
from typing import Protocol

from pydantic import BaseModel

from pypsa_app.backend.errors import (
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.settings import settings
from runner.control import validate_job_id as _validate_job_id_format
from runner.protocols import JobSurface

__all__ = [
    "BackendBusyError",
    "CollectResult",
    "ComputeBackend",
    "Mirror",
    "compute_backend_for",
    "contained_path",
    "require_valid_job_id",
    "require_valid_workdir",
    "validate_workdir",
]


def contained_path(root: str, path: str) -> str | None:
    """`path` resolved lexically against `root`, `None` if it leaves the root."""
    if ".." in PurePath(path).parts:
        return None
    root = posixpath.normpath(root)
    resolved = posixpath.normpath(posixpath.join(root, path))
    if resolved != root and not resolved.startswith(root.rstrip("/") + "/"):
        return None
    return resolved


class CollectResult(BaseModel):
    """What `ComputeBackend.collect` brought back, or found already current.

    `skipped_paths` names every workdir-relative path the pull left alone
    because the hub's own copy was newer (hub-wins), empty for a backend
    that pulled everything or never needed to pull at all.
    """

    skipped_paths: list[str] = []


class BackendBusyError(Exception):
    """The exec host has no free slot.

    Flow control for `run_job.launch`, which polls `create` on it. Never a
    client refusal, so not a `DomainError`.
    """

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class Mirror(Protocol):
    """How a backend's outputs and workdir paths reach the hub."""

    async def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        """Bring the run's outputs back to the hub.

        `pull` is a list of rsync filter patterns, workdir-relative, or `None`
        to pull everything the backend allows.
        """
        ...

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        """`path` relative to the execution root, `None` when it lies outside."""
        ...

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        """Last `limit` bytes of a regular file in the execution root, else `None`."""
        ...


class ComputeBackend(JobSurface, Mirror, Protocol):
    """Where a run's job executes, in-process or over SSH.

    Every `JobSurface` verb, async, plus the three `Mirror` verbs that reach the
    run's outputs. `create` answers `(status, created)`, `created` false when the
    job id already existed.
    """


def validate_workdir(workdir: str) -> None:
    """Raise `ValueError` unless `workdir` is an absolute path.

    Shared by every adapter so a bad workdir is caught client-side, the same
    way regardless of which backend runs the job.
    """
    if not PurePath(workdir).is_absolute():
        msg = f"workdir must be an absolute path: {workdir!r}"
        raise ValueError(msg)


def require_valid_workdir(workdir: str) -> None:
    """`validate_workdir`, mapped to `UnprocessableError(...)`.

    Shared by every adapter so a bad workdir is caught client-side rather
    than each one mapping the same `ValueError` on its own.
    """
    try:
        validate_workdir(workdir)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc


def require_valid_job_id(job_id: str) -> None:
    """`runner.control.validate_job_id`, mapped to `UnprocessableError(...)`.

    Shared by every adapter for the same reason as `require_valid_workdir`.
    """
    try:
        _validate_job_id_format(job_id)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc


def compute_backend_for(row: ComputeBackendRow) -> ComputeBackend:
    """The `ComputeBackend` for a `ComputeBackendRow` row, matched on its type.

    `local` builds the in-process adapter, `slurm-ssh` the SSH one built
    from its matching entry in `settings.backends_file_path`. An inactive row
    is refused before anything is built.
    """
    if not row.is_active:
        msg = f"backend {row.name} is inactive"
        raise UnavailableError(msg)

    if row.type == BackendType.LOCAL:
        from pypsa_app.backend.services.runs.compute.local import (  # noqa: PLC0415
            LocalComputeBackend,
        )

        return LocalComputeBackend.from_settings()

    if row.type == BackendType.SLURM_SSH:
        from pypsa_app.backend.services.runs.backends_file import (  # noqa: PLC0415
            SlurmSshBackendSpec,
            load_backends_file,
        )
        from pypsa_app.backend.services.runs.compute.slurm_ssh import (  # noqa: PLC0415
            SlurmSshComputeBackend,
        )

        for spec in load_backends_file(settings.backends_file_path):
            if isinstance(spec, SlurmSshBackendSpec) and spec.name == row.name:
                return SlurmSshComputeBackend.from_spec(spec)
        msg = f"backend {row.name!r} is not declared in the backends file"
        raise UnavailableError(msg)

    msg = f"backend type {row.type} is not available yet"
    raise UnavailableError(msg)
