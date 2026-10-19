"""`ComputeBackend`: the seam between run orchestration and where a job runs.

The protocol's vocabulary is runner's own pydantic models
(`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal,
so a caller (the run flow, later phases) speaks one language regardless of
which adapter answers: `services/runs/compute/local.py`'s `LocalComputeBackend`
wraps `runner.backend.ShellBackend` in-process, over whichever runtime
the app's `RUN_*` settings name, for the `local` sentinel backend in either
deployment mode. `services/runs/compute/slurm_ssh.py`'s `SlurmSshComputeBackend`
drives a Slurm cluster over SSH for a `slurm-ssh` backend. `compute_backend_for`
is the one place a `ComputeBackendRow` becomes one or the other.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePath
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.settings import settings
from runner.control import validate_job_id as _validate_job_id_format

if TYPE_CHECKING:
    from runner.control import Stream
    from runner.models import (
        HealthResponse,
        JobCreate,
        JobStatusResponse,
        TailResponse,
    )

__all__ = [
    "TRANSIENT_STATUSES",
    "CollectResult",
    "ComputeBackend",
    "ComputeError",
    "JobNotFoundError",
    "compute_backend_for",
    "contained_path",
    "require_valid_job_id",
    "require_valid_workdir",
    "validate_workdir",
]


# Where a cluster executor writes a job's own stdout: the fork's slurm profile
# (`--output=logs/slurm/%x-%j.out`) and the slurm executor plugin's default
# (`.snakemake/slurm_logs/<rule>/<wildcards>/%j.log`).
JOB_LOG_DIRS = ("logs/slurm", ".snakemake/slurm_logs")
_EXTERNAL_JOBID = re.compile(r"[0-9]+(?:_[0-9]+)?")


def valid_external_jobid(value: str) -> bool:
    """A scheduler job id as Slurm prints it: digits, or `<array>_<task>`."""
    return _EXTERNAL_JOBID.fullmatch(value) is not None


def job_log_matches(name: str, external_jobid: str) -> bool:
    """Whether a log file name carries `external_jobid` as a whole number."""
    pattern = rf"(?<![0-9]){re.escape(external_jobid)}(?![0-9])"
    return re.search(pattern, name) is not None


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


class ComputeError(DomainError):
    """A refusal or failure talking to a compute backend."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class ComputeBusyError(ComputeError):
    """The exec host has no free slot. No other 503 means busy."""

    def __init__(self, detail: str) -> None:
        super().__init__(503, detail)


class JobNotFoundError(ComputeError):
    """No job with this id exists on this backend. Always constructed with 404."""


# Status codes a caller should treat as worth retrying rather than giving up
# on the run outright (a backend restart, a slow connection to the SSH
# backend's remote host, a mid-request connection reset), mirroring the poll
# loop's own transient/permanent split.
TRANSIENT_STATUSES = frozenset({502, 503, 504})


class ComputeBackend(Protocol):
    """Where a run's job executes, in-process or over SSH.

    Synchronous, each adapter hides its own async surface behind the seam.
    """

    @property
    def study_config(self) -> dict[str, Any]:
        """Workflow config a study submission on this backend starts from."""
        ...

    def create(
        self, job_id: str, spec: JobCreate, keep: list[str]
    ) -> JobStatusResponse:
        """Launch a new run, or hand back the existing one for the same id.

        `keep` is the run's workflow-declared cache patterns, which a backend
        that mirrors the workdir must protect from its push's deletions.
        """
        ...

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """This run's current state."""
        ...

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        """One chunk of `stream` (`console` or `events`), starting at `offset`."""
        ...

    def workdir_relative(self, workdir: str, path: str) -> str | None:
        """`path` relative to the execution root, `None` when it lies outside."""
        ...

    def read_workdir_tail(self, workdir: str, path: str, limit: int) -> str | None:
        """Last `limit` bytes of a regular file in the execution root, else `None`."""
        ...

    def find_job_logs(self, workdir: str, external_jobid: str) -> list[str]:
        """Execution-root-relative paths of the scheduler's own log files for
        the job it numbered `external_jobid`, under `logs/slurm` and
        `.snakemake/slurm_logs`; empty for a local run or an unknown id."""
        ...

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Terminate the run's process group, a no-op if it already exited."""
        ...

    def delete(self, job_id: str, workdir: str) -> None:
        """Cancel if still live, then remove the job's control directory."""
        ...

    def health(self) -> HealthResponse | None:
        """This backend's own reported health, or `None` if unreachable.

        Never raises: a transport failure or an unparsable response is
        reported as `None`, the same as an adapter that never got an answer.
        """
        ...

    def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        """Bring the run's outputs back to the hub.

        `pull` is a list of rsync filter patterns, workdir-relative, or
        `None` to pull everything the backend allows. Empty for a backend
        whose runs already execute at the hub, like `LocalComputeBackend`.
        """
        ...


def validate_workdir(workdir: str) -> None:
    """Raise `ValueError` unless `workdir` is an absolute path.

    Shared by every adapter so a bad workdir is caught client-side, the same
    way regardless of which backend runs the job.
    """
    if not PurePath(workdir).is_absolute():
        msg = f"workdir must be an absolute path: {workdir!r}"
        raise ValueError(msg)


def require_valid_workdir(workdir: str) -> None:
    """`validate_workdir`, mapped to `ComputeError(422, ...)`.

    Shared by every adapter so a bad workdir is caught client-side rather
    than each one mapping the same `ValueError` on its own.
    """
    try:
        validate_workdir(workdir)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


def require_valid_job_id(job_id: str) -> None:
    """`runner.control.validate_job_id`, mapped to `ComputeError(422, ...)`.

    Shared by every adapter for the same reason as `require_valid_workdir`.
    """
    try:
        _validate_job_id_format(job_id)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


def compute_backend_for(row: ComputeBackendRow) -> ComputeBackend:
    """The `ComputeBackend` for a `ComputeBackendRow` row, matched on its type.

    `local` builds the in-process adapter, `slurm-ssh` the SSH one built
    from its matching entry in `settings.backends_file_path`.
    """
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
        raise ComputeError(500, msg)

    msg = f"backend type {row.type} is not available yet"
    raise ComputeError(501, msg)
