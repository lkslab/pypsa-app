"""`ComputeBackend` is the seam between run orchestration and where a job runs.

The protocol's vocabulary is runner's own pydantic models
(`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal,
so a caller (the run flow, later phases) speaks one language regardless of
which backend answers. `services/runs/compute/adapter.py`'s `ComputeAdapter` is
the one implementation. It wraps three surfaces: a `JobSurface` (the in-process
`runner.backend.ShellBackend`, or the exec-host client), a `Mirror` for the
workdir's path and output verbs (`compute/mirror.py`'s `HubMirror` for the
`local` sentinel backend, or the `SlurmSshTransport` for a `slurm-ssh` one), and
the transport underneath the shell. `compute_backend_for` is the one place a
`ComputeBackendRow` becomes one of them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Protocol

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import BackendType, ComputeBackendRow, Project
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.git import ls_files
from pypsa_app.backend.workdir.layout import escape_pattern
from pypsa_app.backend.workdir.manifest import link_hash, read_manifest, store_links
from pypsa_app.backend.workdir.paths import read_project_identity
from pypsa_app.backend.workdir.record import RECORD_SUFFIX
from pypsa_app.backend.workflows.profile import profile_for_project
from runner.control import contained_path
from runner.control import validate_job_id as _validate_job_id_format
from runner.errors import TransportError
from runner.protocols import JobSurface
from runner.transports.slurm_ssh import (
    CollectResult,
    MirrorRules,
    ProfileError,
    ProfileResources,
    ProposalState,
    SlurmSshTransport,
)
from runner.transports.ssh import SshSession, SshTarget, ssh_control_root

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
    from runner.contentstore import Store
    from runner.mirrorfiles import FetchOutcome, FetchRequest, MirrorEntry

__all__ = [
    "BackendBusyError",
    "BackendResolver",
    "CollectResult",
    "ComputeBackend",
    "Mirror",
    "ProfileError",
    "ProposalState",
    "compute_backend_for",
    "contained_path",
    "mirror_rules",
    "require_valid_job_id",
    "require_valid_workdir",
    "resolve_backend",
    "resolve_profile",
    "resolver",
    "retrieved_roots",
    "slurm_transport",
    "validate_workdir",
]

logger = logging.getLogger(__name__)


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

    async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
        """Run the run's site proposal to the hub once and report where it stands."""
        ...

    @property
    def shares_storage(self) -> bool:
        """Whether the workdir is the hub's own filesystem, so nothing to index."""
        ...

    async def index(self, workdir: str, *, hash_budget: float) -> list[MirrorEntry]:
        """List the files of the backend's mirror of `workdir`.

        `hash_budget` caps the seconds spent hashing, so entries may come back
        without a hash.
        """
        ...

    async def fetch(
        self,
        workdir: str,
        requests: list[FetchRequest],
        store: Store,
        *,
        on_progress: Callable[[int], None] | None = None,
        discard_mismatch: bool = False,
    ) -> list[FetchOutcome]:
        """Bring the requested paths into `store`, one outcome per request.

        `on_progress` receives the byte size of the transfer in flight. With
        `discard_mismatch`, a file whose hash differs from a known one is not
        stored: its outcome carries the real digest and `stored=False`.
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

    Every `JobSurface` verb, `usage` included, async, plus the three `Mirror` verbs
    that reach the run's outputs. `create` answers `(status, created)`, `created`
    false when the job id already existed.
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


def retrieved_roots(workdir: str) -> tuple[str, ...]:
    """The root-anchored dirs the cluster owns, from the project's model profile.

    The workdir's identity stamp names the project. Needs no git listing, so the
    pull works whatever the hub's git state.
    """
    project_id = read_project_identity(Path(workdir))
    if project_id is None:
        return ()
    with new_session() as db:
        project = db.get(Project, project_id)
        profile = profile_for_project(project) if project is not None else None
    if profile is None:
        return ()
    return tuple(f"/{root}" for root in profile.retrieved_inputs)


def mirror_rules(workdir: str) -> MirrorRules:
    """What the push must honour for `workdir`, from its project's model and git state.

    Gitignored files under the retrieved roots never overwrite the cluster's copy.
    """
    roots = retrieved_roots(workdir)
    if not roots:
        return MirrorRules()
    listing = ls_files(
        Path(workdir),
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "--",
        *[root.lstrip("/") for root in roots],
    )
    if listing is None:
        # Pushing without these would overwrite the cluster's downloads.
        msg = "could not list the workdir's ignored inputs"
        raise UnavailableError(msg)
    ignored = []
    for path in listing:
        if "\n" in path:
            logger.warning("Pushing an ignored input whose name holds a newline")
            continue
        ignored.append(f"/{escape_pattern(path)}")
    return MirrorRules(retrieved_roots=roots, ignored_paths=tuple(ignored))


def store_link_patterns(workdir: str, *, filled_only: bool = False) -> list[str]:
    """The workdir's store links as root-anchored rsync patterns.

    With `filled_only`, only the links the manifest names with the link's own hash,
    the fill links; every other link is hub-authored and pushed as content.
    """
    root = Path(workdir)
    paths = store_links(root)
    if filled_only:
        named = {e.path: e.hash for e in read_manifest(root).entries}
        paths = [
            p
            for p in paths
            if (h := link_hash(root / p)) is not None and named.get(p) == h
        ]
    return [f"/{escape_pattern(path)}" for path in paths]


def slurm_transport(spec: SlurmSshBackendSpec) -> SlurmSshTransport:
    """A `SlurmSshTransport` over a fresh `SshSession` for `spec`.

    Sockets sit under `ssh_control_root()`, as a shared `/data` can refuse `link()`.
    A refused control root is an `UnavailableError`.
    """
    target = SshTarget(
        name=spec.name,
        host=spec.host,
        user=spec.user,
        key_path=spec.key_path,
        known_hosts=spec.known_hosts,
    )
    try:
        control_root = ssh_control_root()
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc
    return SlurmSshTransport(
        SshSession(target, control_root),
        remote_root=spec.remote_root,
        profile=spec.profile,
        rules=mirror_rules,
        roots=retrieved_roots,
        links=store_link_patterns,
        push_links=partial(store_link_patterns, filled_only=True),
        # Converted records are hub-side state at any depth, rebuilt on pull.
        sync_excludes=(f"*{RECORD_SUFFIX}/",),
    )


async def resolve_profile(transport: SlurmSshTransport) -> ProfileResources:
    """`transport.resolve_profile()`, a transport failure an `UnavailableError`.

    A `ProfileError` passes through, its prose is the caller's to show.
    """
    try:
        return await transport.resolve_profile()
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc


def compute_backend_for(row: ComputeBackendRow) -> ComputeBackend:
    """The `ComputeBackend` for a row, `local` or `slurm-ssh` per its entry.

    An inactive row is refused.
    """
    if not row.is_active:
        msg = f"backend {row.name} is inactive"
        raise UnavailableError(msg)

    if row.type == BackendType.LOCAL:
        from pypsa_app.backend.services.runs.compute.adapter import (  # noqa: PLC0415
            ComputeAdapter,
        )

        return ComputeAdapter.from_settings()

    if row.type == BackendType.SLURM_SSH:
        from pypsa_app.backend.services.runs.backends_file import (  # noqa: PLC0415
            SlurmSshBackendSpec,
            load_backends_file,
        )
        from pypsa_app.backend.services.runs.compute.adapter import (  # noqa: PLC0415
            slurm_backend,
        )

        for spec in load_backends_file(settings.backends_file_path):
            if isinstance(spec, SlurmSshBackendSpec) and spec.name == row.name:
                return slurm_backend(slurm_transport(spec), spec)
        msg = f"backend {row.name!r} is not declared in the backends file"
        raise UnavailableError(msg)

    msg = f"backend type {row.type} is not available yet"
    raise UnavailableError(msg)


type BackendResolver = Callable[[ComputeBackendRow], ComputeBackend]

resolver: Holder[BackendResolver] = Holder(lambda: compute_backend_for)


def resolve_backend(row: ComputeBackendRow) -> ComputeBackend:
    """The `ComputeBackend` for a row through the installed resolver."""
    return resolver.current()(row)
