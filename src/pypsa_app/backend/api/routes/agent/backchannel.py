"""Endpoints the agent service calls with a turn token.

The token embeds the turn's user, so these routes authorize as that user
without a session cookie or API key.
"""

import contextlib
import logging
import uuid
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_run
from pypsa_app.backend.api.routes.projects import resolve_workspace_workflow
from pypsa_app.backend.api.routes.runs import _get_user_backends
from pypsa_app.backend.models import (
    AgentMessage,
    Network,
    Project,
    Report,
    Run,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.schemas.agent import (
    AgentNetworkPromotedResponse,
    AgentReportCreate,
    AgentReportCreatedResponse,
    AgentRunCreate,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkspaceCreate,
    AgentWorkspaceCreatedResponse,
)
from pypsa_app.backend.schemas.project import PromoteRequest, WorkspaceStatusResponse
from pypsa_app.backend.services.agent_report import markdown_to_report_content
from pypsa_app.backend.services.backend_registry import (
    LOCAL_BACKEND_URL,
    backend_registry,
)
from pypsa_app.backend.services.project_workdir import (
    ensure_project_dirs,
    promote_network,
)
from pypsa_app.backend.services.run_dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.run_status import coarse_from_job_status
from pypsa_app.backend.services.workdir_git import GitReadError
from pypsa_app.backend.services.workspace import ensure_ground_truth, workspace_status
from pypsa_app.backend.tasks import create_workspace_flow, queue_task
from pypsa_app.backend.utils.agent_token import verify_turn_token

logger = logging.getLogger(__name__)

router = APIRouter()


class TurnContext(NamedTuple):
    user: User
    turn: AgentMessage


def get_turn_context(
    authorization: Annotated[str, Header()],
    db: Session = Depends(get_db),
) -> TurnContext:
    """Resolve the Bearer turn token to its user and message. 401 on anything invalid.

    The turn's message must exist and belong to the token's user, since every
    route here works from the message's session.
    """
    token = authorization.removeprefix("Bearer ").strip()
    data = verify_turn_token(token)
    if data is None:
        raise HTTPException(401, "Invalid turn token")
    user = db.get(User, data.user_id)
    if user is None:
        raise HTTPException(401, "Invalid turn token")
    turn = db.get(AgentMessage, data.turn_id)
    if turn is None or turn.session.user_id != user.id:
        raise HTTPException(401, "Invalid turn token")
    return TurnContext(user, turn)


@router.post("/reports", status_code=201)
def create_agent_report(
    body: AgentReportCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportCreatedResponse:
    """Save agent markdown as a regular report, filed where the session is.

    A report the agent writes belongs to the same project as the chat that
    asked for it, so it reads like the rest of the project's work.
    """
    user = context.user
    content = markdown_to_report_content(body.markdown)
    report = Report(
        user_id=user.id,
        project_id=context.turn.session.project_id,
        name=body.name,
        content=content.model_dump(mode="json"),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)


@router.get("/networks")
def list_agent_networks(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[dict[str, str]]:
    """Minimal network listing for the agent, scoped to the session's project.

    A project and its contents share one owner, so the project filter alone is
    already owner scoped. Sessions outside a project see everything they own.
    """
    session = context.turn.session
    scope = (
        Network.project_id == session.project_id
        if session.project_id is not None
        else Network.user_id == context.user.id
    )
    networks = db.scalars(select(Network).where(scope)).all()
    return [{"id": str(n.id), "name": n.name or ""} for n in networks]


@router.post("/networks/promote", status_code=201)
def promote_agent_network(
    body: PromoteRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentNetworkPromotedResponse:
    """Promote a produced .nc in the session's project into a saved network."""
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project")
    run = None
    if body.run_id is not None:
        run = load_run(db, body.run_id)
        if run is None or run.project_id != project.id:
            raise HTTPException(422, "run does not belong to this project")
    try:
        result = promote_network(db, project, body.path, context.user, run)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    db.refresh(result.network)
    logger.info(
        "Agent network promoted",
        extra={
            "network_id": str(result.network.id),
            "created_by": context.user.username,
        },
    )
    return AgentNetworkPromotedResponse(
        network_id=result.network.id, name=result.network.name or ""
    )


def _session_project(db: Session, context: TurnContext) -> Project:
    """The session's project, or a 409 when it has none."""
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project")
    return project


@router.post("/workspace")
async def create_agent_workspace(
    body: AgentWorkspaceCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentWorkspaceCreatedResponse:
    """Clone and pin the session project's workflow in the background. Once only."""
    project = _session_project(db, context)
    if workspace_status(project) == "ready" or project.workflow_sha is not None:
        raise HTTPException(409, "project already has a workspace")
    workflow_url = resolve_workspace_workflow(project, body.workflow)
    queued = await queue_task(
        create_workspace_flow,
        owner=context.user,
        db=db,
        project_id=str(project.id),
        workflow_url=workflow_url,
        ref=body.ref,
    )
    return AgentWorkspaceCreatedResponse(task_id=queued.task_id)


@router.get("/workspace")
def get_agent_workspace(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> WorkspaceStatusResponse:
    """Report the session project's workspace status, repairing the pin lazily."""
    project = _session_project(db, context)
    with contextlib.suppress(GitReadError):
        ensure_ground_truth(db, project)
    return WorkspaceStatusResponse(
        status=workspace_status(project),
        workflow_url=project.workflow_url,
        workflow_ref=project.workflow_ref,
        workflow_sha=project.workflow_sha,
    )


def _create_hpc_agent_run(
    db: Session,
    user: User,
    project: Project,
    backend: SnakedispatchBackend,
    session_id: uuid.UUID,
    body: AgentRunCreate,
    snakemake_args: list[str] | None,
) -> Run:
    """Submit through Snakedispatch's HTTP client and insert the row it returns.

    Synchronous end to end (the client's blocking submit call, the DB writes),
    so the route runs it in a thread rather than awaiting it on the event loop.
    """
    payload = {
        "workflow": project.workflow_url,
        "workdir_key": str(project.id),
        "configfile": body.configfile,
        "snakemake_args": snakemake_args,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    client = backend_registry.require_client(backend.id)
    result = client.submit_job(payload)

    # This phase, the run's own id and its Snakedispatch job id are the same
    # value; they diverge once local runs execute through a Prefect flow.
    snakedispatch_job_id = uuid.UUID(result["job_id"])
    run = Run(
        id=snakedispatch_job_id,
        snakedispatch_job_id=snakedispatch_job_id,
        user_id=user.id,
        backend_id=backend.id,
        agent_session_id=session_id,
        project_id=project.id,
        workflow=project.workflow_url,
        configfile=body.configfile,
        snakemake_args=snakemake_args,
        status=coarse_from_job_status(result.get("status", "PENDING")),
    )
    db.add(run)
    db.commit()
    db.refresh(run, ["owner", "backend", "networks", "agent_session"])
    return run


@router.post("/runs", status_code=201)
async def create_agent_run(
    body: AgentRunCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunCreatedResponse:
    """Dispatch a keyed run in the session's project workdir.

    The run reuses the project's pinned workflow and is keyed on the project id,
    so snakedispatch serializes concurrent runs on the same workdir instead of
    the app rejecting them.
    """
    user = context.user
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project to run against")
    if not project.workflow_url:
        raise HTTPException(
            409, "Project has no workflow pinned; call create_workspace first"
        )

    available = _get_user_backends(user, db)
    if not available:
        raise HTTPException(503, "No execution backends available")
    if body.backend_id is not None:
        backend = next((b for b in available if b.id == body.backend_id), None)
        if backend is None:
            raise HTTPException(403, "You don't have access to the requested backend")
    elif len(available) == 1:
        backend = available[0]
    else:
        raise HTTPException(
            400, "backend_id is required when multiple backends are available"
        )

    ensure_project_dirs(project.id)
    # Snakedispatch has no targets field, so targets ride the tail of snakemake_args.
    snakemake_args = (body.snakemake_args or []) + (body.targets or []) or None

    if backend.url == LOCAL_BACKEND_URL:
        params = RunCreateParams(
            workflow=project.workflow_url,
            configfile=body.configfile,
            snakemake_args=snakemake_args,
            agent_session_id=session.id,
        )
        run = await dispatch_run(
            db, user=user, project=project, backend=backend, params=params
        )
        logger.info(
            "Agent run created",
            extra={"run_id": str(run.id), "created_by": user.username},
        )
        return AgentRunCreatedResponse(
            run_id=run.id,
            status=run.status,
            name=body.configfile,
        )

    run = await run_in_threadpool(
        _create_hpc_agent_run,
        db,
        user,
        project,
        backend,
        session.id,
        body,
        snakemake_args,
    )
    logger.info(
        "Agent run created",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentRunCreatedResponse(
        run_id=run.id,
        status=run.status,
        name=body.configfile,
    )


@router.get("/runs/{run_id}")
def get_agent_run(
    run_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunStatusResponse:
    """Status of a run linked to this turn's session, read from the DB only.

    The sync loop keeps the row fresh, so this never calls snakedispatch. A run
    not linked to this session is a 404, same as a missing one, to not leak it.
    """
    run = db.get(Run, run_id)
    if run is None or run.agent_session_id != context.turn.session.id:
        raise HTTPException(404, "Run not found")
    return AgentRunStatusResponse(
        run_id=run.id,
        status=run.status,
        exit_code=run.exit_code,
        jobs_finished=run.jobs_finished,
        total_job_count=run.total_job_count,
        completed_at=run.completed_at,
    )
