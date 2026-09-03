"""Dispatching a new run onto its Prefect run flow, local or HPC.

Mirrors ``tasks/dispatch.py``'s ``queue_task``: submit, then insert a row keyed
on the flow run's own id rather than waiting on it to report back. The flow
loads its row itself (see ``tasks/run_flows.py``), so the API never races the
flow for who creates the row first.

Both backends go through here: a local backend runs the workflow in-process
(``run-workflow-local``), any other backend submits to and polls Snakedispatch
from inside the wrapper flow (``run-workflow-snakedispatch``) instead of the
route calling Snakedispatch itself. That is why a Snakedispatch submission
failure is never raised here — it surfaces as a FAILED/CRASHED run once the
flow gets to it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from prefect.deployments.flow_runs import arun_deployment
from prefect.exceptions import ObjectNotFound

from pypsa_app.backend.models import Run, RunStatus, Visibility
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.config_snapshot import run_config_snapshot
from pypsa_app.backend.tasks.serving import RUN_DEPLOYMENT_NAME

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, SnakedispatchBackend, User
    from pypsa_app.backend.schemas.run import RunKind

logger = logging.getLogger(__name__)

# Flow names, matching the ``@flow(name=...)`` decorators in tasks/run_flows.py.
_LOCAL_FLOW_NAME = "run-workflow-local"
_SNAKEDISPATCH_FLOW_NAME = "run-workflow-snakedispatch"


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    git_ref: str | None = None
    snakemake_args: list[str] | None = None
    extra_files: dict[str, str] | None = None
    callback_url: str | None = None
    visibility: Visibility = Visibility.PRIVATE
    agent_session_id: uuid.UUID | None = None
    kind: RunKind = "study"


def _insert_run(
    db: Session,
    *,
    flow_run_id: uuid.UUID,
    user: User,
    project: Project,
    backend: SnakedispatchBackend,
    params: RunCreateParams,
    config_snapshot: str | None,
) -> Run:
    """Blocking insert of the row the flow will load by its own id.

    Pinned at creation: ``QUEUED`` and no Snakedispatch job id yet, whichever
    backend this runs on. The flow writes everything else, including the job
    id once (and if) it submits one.
    """
    run = Run(
        id=flow_run_id,
        snakedispatch_job_id=None,
        user_id=user.id,
        backend_id=backend.id,
        project_id=project.id,
        agent_session_id=params.agent_session_id,
        workflow=params.workflow,
        configfile=params.configfile,
        git_ref=params.git_ref,
        snakemake_args=params.snakemake_args,
        extra_files=params.extra_files,
        callback_url=params.callback_url,
        visibility=params.visibility,
        config_snapshot=config_snapshot,
        status=RunStatus.QUEUED,
        kind=params.kind,
    )
    db.add(run)
    db.commit()
    db.refresh(run, ["owner", "backend", "networks", "agent_session"])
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
    flow_name = (
        _LOCAL_FLOW_NAME
        if backend.url == LOCAL_BACKEND_URL
        else _SNAKEDISPATCH_FLOW_NAME
    )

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
        params.git_ref,
    )

    try:
        flow_run = await arun_deployment(
            f"{flow_name}/{RUN_DEPLOYMENT_NAME}", timeout=0
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        # Two startup windows, both retryable rather than a 500: the serve loop
        # registers its deployments asynchronously (no deployment yet), and in
        # local mode the ephemeral Prefect API comes up behind the HTTP server
        # (nothing listening yet).
        raise HTTPException(503, "Run backend is starting up") from e

    run = await run_in_threadpool(
        _insert_run,
        db,
        flow_run_id=flow_run.id,
        user=user,
        project=project,
        backend=backend,
        params=params,
        config_snapshot=config_snapshot,
    )

    logger.info(
        "Run dispatched to %s flow",
        flow_name,
        extra={"run_id": str(run.id), "user": user.username},
    )
    return run


__all__ = ["RunCreateParams", "dispatch_run"]
