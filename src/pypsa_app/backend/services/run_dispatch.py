"""Dispatching a new run onto the local Prefect run flow.

Mirrors ``tasks/dispatch.py``'s ``queue_task``: submit, then insert a row keyed
on the flow run's own id rather than waiting on it to report back. The flow
loads its row itself (see ``tasks/run_flows.py``), so the API never races the
flow for who creates the row first.

Only the local backend goes through here. The server/HPC ``submit_job`` path
stays on the route until phase 3 unifies both onto a flow.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from fastapi import HTTPException
from prefect.deployments.flow_runs import arun_deployment
from prefect.exceptions import ObjectNotFound

from pypsa_app.backend.models import Run, RunStatus, Visibility
from pypsa_app.backend.services.config_snapshot import run_config_snapshot
from pypsa_app.backend.tasks.serving import RUN_DEPLOYMENT_NAME

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, SnakedispatchBackend, User

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    git_ref: str | None = None
    snakemake_args: list[str] | None = None
    extra_files: dict[str, str] | None = None
    env_vars: dict[str, str] | None = None
    callback_url: str | None = None
    visibility: Visibility = Visibility.PRIVATE
    agent_session_id: uuid.UUID | None = None


async def dispatch_run(
    db: Session,
    *,
    user: User,
    project: Project,
    backend: SnakedispatchBackend,
    params: RunCreateParams,
) -> Run:
    """Submit the local run flow and insert the row it will load by its own id.

    ``env_vars`` has nowhere to go yet: the flow always runs snakemake under
    the server's own environment, so a caller asking for per-run variables on
    the local backend gets a 422 rather than a silent no-op.
    """
    if params.env_vars:
        raise HTTPException(
            422, "env_vars are not supported on the local run backend yet"
        )

    # Captured before submission: the flow's own _load_spec retries for the
    # committed row for only ~5s, and the snapshot fetch can itself take up to
    # 5s, so fetching it after the flow is already running risks losing that
    # race and stranding the row QUEUED forever.
    config_snapshot = run_config_snapshot(
        project.id, params.workflow, params.configfile, params.git_ref
    )

    try:
        flow_run = await arun_deployment(
            f"run-workflow-local/{RUN_DEPLOYMENT_NAME}", timeout=0
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        # Two startup windows, both retryable rather than a 500: the serve loop
        # registers its deployments asynchronously (no deployment yet), and in
        # local mode the ephemeral Prefect API comes up behind the HTTP server
        # (nothing listening yet).
        raise HTTPException(503, "Run backend is starting up") from e

    run = Run(
        id=flow_run.id,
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
    )
    db.add(run)
    db.commit()
    db.refresh(run, ["owner", "backend", "networks", "agent_session"])

    logger.info(
        "Run dispatched to local flow",
        extra={"run_id": str(run.id), "user": user.username},
    )
    return run


__all__ = ["RunCreateParams", "dispatch_run"]
