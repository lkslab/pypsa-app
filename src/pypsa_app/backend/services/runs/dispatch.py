"""Dispatching a new run onto the one run flow, local or HPC alike.

Mirrors ``tasks/dispatch.py``'s ``queue_task``: submit, then insert a row keyed
on the flow run's own id rather than waiting on it to report back. The flow
loads its row itself (see ``tasks/run_flow.py``), so the API never races the
flow for who creates the row first.

Every backend goes through the same deployment: the flow resolves its own
``ComputeBackend`` from the row (in-process for local, over HTTP otherwise)
and does the create/monitor/finalize itself, instead of the route talking to
a compute backend directly. That is why a submission failure is never raised
here — it surfaces as a FAILED/CRASHED run once the flow gets to it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from prefect.deployments.flow_runs import arun_deployment
from prefect.exceptions import ObjectNotFound
from sqlalchemy import exists, or_, select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import DomainError, TaskBackendUnavailableError
from pypsa_app.backend.models import (
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    backend_allowlist,
)
from pypsa_app.backend.permissions import is_admin
from pypsa_app.backend.services.projects.config_snapshot import run_config_snapshot
from pypsa_app.backend.services.projects.workdir import has_workflow
from pypsa_app.backend.services.runs.backend_registry import (
    BackendRegistry,
    is_local_backend,
)
from pypsa_app.backend.tasks.dispatch import RUN_DEPLOYMENT_NAME
from pypsa_app.backend.tasks.run_flow import ADOPT_FLOW_NAME, RUN_FLOW_NAME

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.run import RunKind

logger = logging.getLogger(__name__)


class RunRequestError(DomainError):
    """A run request was refused before dispatch. Status is per refusal."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    snakemake_args: list[str] | None = None
    extra_files: dict[str, str] | None = None
    pull: list[str] | None = None
    callback_url: str | None = None
    agent_session_id: uuid.UUID | None = None
    kind: RunKind = "study"


def get_user_backends(user: User, db: Session) -> Sequence[SnakedispatchBackend]:
    """Return active backends available to the user.

    An admin gets every active backend. A member gets every active backend
    with no allowlist rows at all (open to everyone) plus every active
    backend with a row naming them: a backend is restricted exactly when it
    has at least one allowlist row.
    """
    if is_admin(user):
        return db.scalars(
            select(SnakedispatchBackend)
            .where(SnakedispatchBackend.is_active.is_(True))
            .order_by(SnakedispatchBackend.name)
        ).all()

    is_restricted = exists(
        select(backend_allowlist.c.backend_id).where(
            backend_allowlist.c.backend_id == SnakedispatchBackend.id
        )
    )
    is_allowlisted_for_user = exists(
        select(backend_allowlist.c.backend_id).where(
            backend_allowlist.c.backend_id == SnakedispatchBackend.id,
            backend_allowlist.c.user_id == user.id,
        )
    )
    return db.scalars(
        select(SnakedispatchBackend)
        .where(
            SnakedispatchBackend.is_active.is_(True),
            or_(~is_restricted, is_allowlisted_for_user),
        )
        .order_by(SnakedispatchBackend.name)
    ).all()


def resolve_run_target(
    db: Session,
    *,
    user: User,
    project: Project,
    backend_id: uuid.UUID | None,
    extra_files: dict[str, str] | None,
    registry: BackendRegistry,
) -> tuple[SnakedispatchBackend, str]:
    """Resolve the backend and workflow string a run executes with.

    One resolver for both creation routes (human and agent), so backend
    selection and workflow-readiness rules apply identically everywhere,
    down to the error details. Returns the workflow as ``project.path`` for a
    registered project (its own checkout, run in place) or
    ``project.workflow_url`` for a provisioned one (its cloned workflow).
    """
    available = get_user_backends(user, db)
    if not available:
        raise RunRequestError(503, "No execution backends available")

    if backend_id is not None:
        backend = next((b for b in available if b.id == backend_id), None)
        if backend is None:
            raise RunRequestError(403, "You don't have access to the requested backend")
    elif len(available) == 1:
        backend = available[0]
    else:
        # The assistant's run tool never sends a backend_id, so more than one
        # available backend must not always 400. When the local sentinel is
        # among them it is the unambiguous default, and only a choice among
        # multiple non-local backends is genuinely ambiguous.
        local = next((b for b in available if is_local_backend(b)), None)
        if local is None:
            raise RunRequestError(
                400, "backend_id is required when multiple backends are available"
            )
        backend = local

    # An active row with no registered adapter (e.g. slurm-ssh, #120) still
    # lists and selects, so this must refuse it before any project check or
    # row insert, not leave it to fail later inside the flow.
    registry.require_backend(backend.id)

    if project.path is not None:
        if not is_local_backend(backend):
            raise RunRequestError(
                422, "registered projects can only run on the local backend"
            )
        if not has_workflow(project):
            raise RunRequestError(409, f"project directory unavailable: {project.path}")
        if extra_files is not None:
            raise RunRequestError(
                422,
                "registered projects run the working tree as-is; drop extra_files "
                "and write them into the directory",
            )
        return backend, project.path

    if project.workflow_url is None or not has_workflow(project):
        raise RunRequestError(409, "project has no workflow; clone one first")
    return backend, project.workflow_url


def _insert_run(
    db: Session,
    *,
    flow_run_id: uuid.UUID,
    project: Project,
    backend: SnakedispatchBackend,
    params: RunCreateParams,
    config_snapshot: str | None,
) -> Run:
    """Blocking insert of the row the flow will load by its own id.

    Pinned at creation: ``QUEUED``, whichever backend this runs on. The flow
    writes everything else.
    """
    run = Run(
        id=flow_run_id,
        backend_id=backend.id,
        project_id=project.id,
        agent_session_id=params.agent_session_id,
        workflow=params.workflow,
        configfile=params.configfile,
        snakemake_args=params.snakemake_args,
        extra_files=params.extra_files,
        pull=params.pull,
        callback_url=params.callback_url,
        config_snapshot=config_snapshot,
        status=RunStatus.QUEUED,
        kind=params.kind,
    )
    db.add(run)
    db.commit()
    db.refresh(run, ["backend", "networks", "agent_session"])
    return run


async def dispatch_run(
    db: Session,
    *,
    user: User,
    project: Project,
    backend: SnakedispatchBackend,
    params: RunCreateParams,
) -> Run:
    """Submit the run flow for ``backend`` and insert the row it will load by its id."""
    # Captured before submission: the flow's own _load_spec retries for the
    # committed row for only ~5s, and the snapshot fetch can itself take up to
    # 5s, so fetching it after the flow is already running risks losing that
    # race and stranding the row QUEUED forever. Blocking (sync httpx, disk
    # reads), so it runs off the event loop.
    config_snapshot = await run_in_threadpool(
        run_config_snapshot,
        project,
        params.workflow,
        params.configfile,
        project.workflow_sha,
    )

    try:
        flow_run = await arun_deployment(
            f"{RUN_FLOW_NAME}/{RUN_DEPLOYMENT_NAME}", timeout=0
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        # Two startup windows, both retryable rather than a 500: the serve loop
        # registers its deployments asynchronously (no deployment yet), and in
        # local mode the ephemeral Prefect API comes up behind the HTTP server
        # (nothing listening yet).
        msg = "Run backend is starting up"
        raise TaskBackendUnavailableError(msg) from e

    run = await run_in_threadpool(
        _insert_run,
        db,
        flow_run_id=flow_run.id,
        project=project,
        backend=backend,
        params=params,
        config_snapshot=config_snapshot,
    )

    logger.info(
        "Run dispatched",
        extra={"run_id": str(run.id), "user": user.username},
    )
    return run


async def dispatch_adoption(run_id: uuid.UUID) -> None:
    """Submit the adoption flow for a RUNNING row whose own flow died.

    Parameterized on the run id (the run's own flow-run id is taken, Prefect
    will not mint it twice). Raises ``TaskBackendUnavailableError`` on the
    same two startup windows as ``dispatch_run``, so the reconcile poller
    leaves the row for its next pass instead of crashing it.
    """
    try:
        await arun_deployment(
            f"{ADOPT_FLOW_NAME}/{RUN_DEPLOYMENT_NAME}",
            parameters={"run_id": run_id},
            timeout=0,
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        msg = "Run backend is starting up"
        raise TaskBackendUnavailableError(msg) from e


__all__ = [
    "RunCreateParams",
    "RunRequestError",
    "dispatch_adoption",
    "dispatch_run",
    "get_user_backends",
    "resolve_run_target",
]
