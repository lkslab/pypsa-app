"""Endpoints the agent service calls with a turn token.

The token embeds the turn's user, so these routes authorize as that user
without a session cookie or API key.
"""

import contextlib
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, NamedTuple

from fastapi import APIRouter, Depends, Form, Header, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_run
from pypsa_app.backend.api.routes.projects import resolve_workspace_workflow
from pypsa_app.backend.models import (
    AgentMessage,
    Network,
    Project,
    Report,
    Run,
    User,
)
from pypsa_app.backend.referee.bundle import ModelName
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import (
    AgentArtifactCheckResponse,
    AgentBaselineRequest,
    AgentBaselineResponse,
    AgentBaselineVariants,
    AgentBundleSubmitResponse,
    AgentFigureCreatedResponse,
    AgentFigureRenderedResponse,
    AgentNetworkPromotedResponse,
    AgentReportCreate,
    AgentReportCreatedResponse,
    AgentRunCreate,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkspaceCreate,
    AgentWorkspaceCreatedResponse,
    FigureRenderRequest,
)
from pypsa_app.backend.schemas.artifacts import (
    ArtifactContent,
    ArtifactEdit,
    ArtifactVerdict,
    ArtifactWrite,
)
from pypsa_app.backend.schemas.project import PromoteRequest, WorkspaceStatusResponse
from pypsa_app.backend.services.agent_artifacts import (
    ArtifactError,
    check_artifacts,
    edit_artifact,
    latest_bundle_run_id,
    read_artifact,
    write_artifact,
)
from pypsa_app.backend.services.agent_baseline import (
    BaselineError,
    baseline_state,
    ensure_baseline,
    find_baseline,
)
from pypsa_app.backend.services.agent_bundle import (
    MANIFEST_NAME,
    BundleError,
    read_manifest,
    submit_bundle,
)
from pypsa_app.backend.services.agent_figures import FIGURE_MEDIA, store_figure
from pypsa_app.backend.services.agent_plots import (
    CARD_IDS,
    PlotError,
    cards_index,
    render_figure,
)
from pypsa_app.backend.services.agent_report import markdown_to_report_content
from pypsa_app.backend.services.baseline_profile import ProfileError, list_variants
from pypsa_app.backend.services.network_import import commit_imported_network
from pypsa_app.backend.services.project_workdir import (
    SESSION_RUNS_DIR,
    WorkspaceNotReadyError,
    promote_network,
)
from pypsa_app.backend.services.run_dispatch import (
    RunCreateParams,
    dispatch_run,
    get_user_backends,
    resolve_run_target,
)
from pypsa_app.backend.services.workdir_git import GitReadError
from pypsa_app.backend.services.workspace import ensure_ground_truth, workspace_status
from pypsa_app.backend.settings import settings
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


def _iter_upload_file(file: UploadFile, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yield an incoming upload in chunks."""
    while chunk := file.file.read(chunk_size):
        yield chunk


@router.post("/figures", status_code=201)
def create_agent_figure(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    file: UploadFile,
    name: Annotated[str, Form(min_length=1, max_length=255)],
    caption: Annotated[str, Form(max_length=2000)] = "",
) -> AgentFigureCreatedResponse:
    """Store a figure a turn produced, under the session's app-owned dir."""
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Figures need a project")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    try:
        figure_id = store_figure(
            project,
            session.id,
            file.filename or "",
            _iter_upload_file(file),
            max_bytes,
        )
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        status = 413 if "too large" in str(exc) else 422
        raise HTTPException(status, str(exc)) from exc
    media_type = FIGURE_MEDIA[Path(figure_id).suffix]
    return AgentFigureCreatedResponse(
        figure_id=figure_id, name=name, caption=caption, media_type=media_type
    )


@router.get("/figures/cards")
def list_agent_figure_cards(
    _context: Annotated[TurnContext, Depends(get_turn_context)],
) -> dict[str, Any]:
    """The plot library's card ids and its README, the plotter tool's routing table."""
    return {"cards": sorted(CARD_IDS), "index": cards_index()}


@router.post("/figures/render", status_code=201)
def render_agent_figure(
    body: FigureRenderRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentFigureRenderedResponse:
    """Render a plot card into the session's figures dir."""
    project = _session_project(db, context)
    try:
        rendered = render_figure(
            db,
            project,
            context.turn.session.id,
            plot_id=body.plot_id,
            params=body.params,
            source=body.source,
            reference=body.reference,
            slug=body.slug,
        )
    except PlotError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return AgentFigureRenderedResponse(**rendered.model_dump())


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
    """Promote a produced network file in the session's project into a network."""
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
        network = promote_network(db, project, body.path, context.user, run)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    commit_imported_network(db, network)
    db.refresh(network)
    logger.info(
        "Agent network promoted",
        extra={
            "network_id": str(network.id),
            "created_by": context.user.username,
        },
    )
    return AgentNetworkPromotedResponse(network_id=network.id, name=network.name or "")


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


@router.post("/runs", status_code=201)
async def create_agent_run(
    body: AgentRunCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir.

    A provisioned project runs a keyed clone of its pinned workflow. A
    registered project runs the user's checkout in place, like the runs route.
    One creation path for every backend: ``dispatch_run`` picks the flow that
    executes it.
    """
    user = context.user
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project to run against")

    # Snakedispatch has no targets field, so targets ride the tail of snakemake_args.
    snakemake_args = (body.snakemake_args or []) + (body.targets or []) or None
    backend, workflow = resolve_run_target(
        db, user=user, project=project, backend_id=body.backend_id, extra_files=None
    )

    params = RunCreateParams(
        workflow=workflow,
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


@router.get("/runs/{run_id}")
def get_agent_run(
    run_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentRunStatusResponse:
    """Status of a run linked to this turn's session, read from the DB only.

    The run's own flow keeps the row fresh (with the reconcile loop as crash
    net), so this never calls snakedispatch. A run not linked to this session
    is a 404, same as a missing one, to not leak it.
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


@router.get("/artifacts/check")
def check_agent_artifacts(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    stage: Stage = "scoping",
) -> AgentArtifactCheckResponse:
    """Run the report and tracker checks at stage. Read-only, scaffolds on first read.

    Registered ahead of ``/artifacts/{name}`` so "check" is never swallowed as
    an artifact name. ``run_prefix`` is only looked up for stage
    ``post-oracle``, the newest completed bundle run of the session if one
    exists, else None.
    """
    project = _session_project(db, context)
    session = context.turn.session
    run_prefix = (
        latest_bundle_run_id(db, session.id) if stage == "post-oracle" else None
    )
    try:
        verdicts = check_artifacts(project, session.id, stage, run_prefix)
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    report = verdicts["report.md"]
    tracker = verdicts["tracker.yaml"]
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefix=run_prefix,
        report=report,
        tracker=tracker,
        passed=not report.failed and not tracker.failed,
    )


@router.get("/artifacts/{name}")
def get_agent_artifact(
    name: str,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactContent:
    """Read a session artifact, scaffolding report.md/tracker.yaml on first read."""
    project = _session_project(db, context)
    try:
        content = read_artifact(project, context.turn.session.id, name)
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return ArtifactContent(name=name, content=content)


@router.put("/artifacts/{name}")
def put_agent_artifact(
    name: str,
    body: ArtifactWrite,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactVerdict:
    """Write a session artifact and run its referee check. Persists regardless."""
    project = _session_project(db, context)
    try:
        verdict = write_artifact(project, context.turn.session.id, name, body.content)
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return ArtifactVerdict(name=name, verdict=verdict)


@router.get("/baseline/variants")
def get_agent_baseline_variants(
    _context: Annotated[TurnContext, Depends(get_turn_context)],
    model: ModelName = "pypsa-eur",
) -> AgentBaselineVariants:
    """The model's config variant names, default variant first.

    A pure knowledge-base lookup, unscoped to the session's project. Still
    turn-token gated, like every other back-channel route.
    """
    try:
        variants = list_variants(settings.knowledge_path, model)
    except ProfileError as exc:
        raise HTTPException(422, str(exc)) from exc
    return AgentBaselineVariants(model=model, variants=variants)


@router.get("/baseline")
def get_agent_baseline(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    model: ModelName = "pypsa-eur",
    variant: str = "config.yaml",
) -> AgentBaselineResponse:
    """The session project's baseline run for ``variant``, or 404 without one."""
    project = _session_project(db, context)
    run = find_baseline(db, project, variant)
    if run is None:
        raise HTTPException(404, "No baseline run for this variant")
    try:
        state = baseline_state(project, run, model=model)
    except (BaselineError, ProfileError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            409, "Baseline overlay is missing from the workdir"
        ) from exc
    return AgentBaselineResponse(
        run_id=state.run_id,
        name=state.variant,
        status=state.status,
        variant=state.variant,
        solved_path=state.solved_path,
        ready=state.ready,
        created=False,
    )


@router.post("/baseline")
async def create_agent_baseline(
    body: AgentBaselineRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBaselineResponse:
    """Find or dispatch the session project's baseline run.

    Backend selection mirrors `create_agent_run`: the caller picks one only
    when more than one is available, `ensure_baseline` then refuses anything
    but the local backend.
    """
    user = context.user
    session = context.turn.session
    project = _session_project(db, context)

    available = get_user_backends(user, db)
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

    try:
        run, created = await ensure_baseline(
            db,
            user=user,
            session=session,
            project=project,
            backend=backend,
            model=body.model,
            variant=body.variant,
        )
        state = baseline_state(project, run, model=body.model)
    except (BaselineError, ProfileError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            409, "Baseline overlay is missing from the workdir"
        ) from exc

    logger.info(
        "Agent baseline %s",
        "created" if created else "reused",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentBaselineResponse(
        run_id=state.run_id,
        name=state.variant,
        status=state.status,
        variant=state.variant,
        solved_path=state.solved_path,
        ready=state.ready,
        created=created,
    )


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch it as a bundle run.

    No request body. The model, variant, and every input are read off the
    session's own artifacts, never handed in by the caller.
    """
    user = context.user
    session = context.turn.session
    project = _session_project(db, context)

    available = get_user_backends(user, db)
    if not available:
        raise HTTPException(503, "No execution backends available")
    if len(available) > 1:
        raise HTTPException(
            400, "backend_id is required when multiple backends are available"
        )
    backend = available[0]

    try:
        run, index = await submit_bundle(
            db, user=user, session=session, project=project, backend=backend
        )
    except (BundleError, ProfileError, ArtifactError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc

    manifest = read_manifest(project, session.id, index)
    logger.info(
        "Agent bundle submitted",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentBundleSubmitResponse(
        run_id=run.id,
        name=f"bundle-o{index}",
        status=run.status,
        model=manifest["model"],
        variant=manifest["variant"],
        configfile=manifest["configfile"],
        targets=manifest["targets"],
        manifest_path=f"{SESSION_RUNS_DIR}/{index}/{MANIFEST_NAME}",
    )


@router.post("/artifacts/{name}/edit")
def edit_agent_artifact(
    name: str,
    body: ArtifactEdit,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactVerdict:
    """Replace the unique occurrence of old_string, then run the referee check."""
    project = _session_project(db, context)
    try:
        verdict = edit_artifact(
            project,
            context.turn.session.id,
            name,
            body.old_string,
            body.new_string,
        )
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return ArtifactVerdict(name=name, verdict=verdict)
