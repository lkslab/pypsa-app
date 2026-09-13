"""Assistant chat sessions. Owner-only, refusals are 404 like other resources."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from agent.inventory import ToolSpec
from pypsa_app.backend.api.deps import (
    UNSET,
    get_active_user,
    get_db,
    get_turn_registry,
    resolve_project_assignment,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Permission,
    Run,
    User,
    Visibility,
)
from pypsa_app.backend.permissions import has_permission
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import (
    AgentArtifactCheckResponse,
    AgentMessageCreate,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionResponse,
    AgentSessionUpdate,
    FigureRenderFailure,
    PendingRun,
    ToolCallDetail,
    TurnStartedResponse,
)
from pypsa_app.backend.schemas.artifacts import ArtifactContent
from pypsa_app.backend.services.agent.artifacts import (
    ArtifactError,
    check_artifacts,
    peek_artifact,
)
from pypsa_app.backend.services.agent.bundle import oracle_run_ids
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.figures import (
    FIGURE_MEDIA,
    figure_path,
    record_render_failure,
)
from pypsa_app.backend.services.agent.knowledge_docs import (
    KnowledgeDocument,
    PolicyFilters,
    SubagentSummary,
    session_document,
    session_subagents,
    session_tools,
)
from pypsa_app.backend.services.agent.session import (
    delete_agent_session,
    find_tool_call,
    open_turn,
)
from pypsa_app.backend.services.agent.stage import session_stage
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.services.project_workdir import (
    WorkspaceNotReadyError,
    project_dir,
)
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES

router = APIRouter()


def _owned_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    """The session, for writes. Owner only, whatever project it sits in."""
    session = db.get(AgentSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(404, "Session not found")
    return session


def _readable_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    """The session, for reads. A public project opens it to everyone.

    Detached again it is the owner's alone, since a session carries no
    visibility of its own to fall back to.
    """
    session = db.get(AgentSession, session_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    readable = (
        session.user_id == user.id
        or has_permission(user, Permission.PROJECTS_MANAGE_ALL)
        or (
            session.project_id is not None
            and session.project is not None
            and session.project.visibility == Visibility.PUBLIC
        )
    )
    if not readable:
        raise HTTPException(404, "Session not found")
    return session


def _validated_model(db: Session, model: str | None, user_id: uuid.UUID) -> str | None:
    if model is not None and model not in agent_capability(db, user_id).models:
        raise HTTPException(422, "Model is not in the allowed list")
    return model


def _pending_runs(
    db: Session, session_ids: list[uuid.UUID]
) -> dict[uuid.UUID, PendingRun]:
    """One query mapping each session to its in-flight run, at most one apiece."""
    if not session_ids:
        return {}
    rows = db.execute(
        select(Run.agent_session_id, Run.id, Run.status)
        .where(
            Run.agent_session_id.in_(session_ids),
            Run.status.notin_(TERMINAL_STATUSES),
            Run.agent_resumed.is_(False),
        )
        # Newest first, so the first row per session is the one kept below. One
        # in-flight run per session by the one-active-run rule, so this only
        # decides the tie if that ever fails to hold.
        .order_by(Run.created_at.desc())
    ).all()
    pending: dict[uuid.UUID, PendingRun] = {}
    for sid, run_id, status in rows:
        pending.setdefault(sid, PendingRun(run_id=run_id, status=status.value))
    return pending


@router.get("/sessions/")
def list_sessions(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filter_q: Annotated[str | None, Query(description="JSON filter AST")] = None,
) -> list[AgentSessionResponse]:
    query = select(AgentSession).where(AgentSession.user_id == user.id)
    query = apply_filter_to_query(
        query,
        filter_q,
        {"project": FieldSpec(AgentSession.project_id, project_coercer)},
    )
    sessions = list(db.scalars(query.order_by(AgentSession.updated_at.desc())))
    pending = _pending_runs(db, [s.id for s in sessions])
    responses = []
    for session in sessions:
        response = AgentSessionResponse.model_validate(session)
        response.pending_run = pending.get(session.id)
        responses.append(response)
    return responses


@router.post("/sessions/", response_model=AgentSessionResponse, status_code=201)
def create_session(
    body: AgentSessionCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSession:
    project = resolve_project_assignment(db, user, user.id, body)
    session = AgentSession(
        user_id=user.id,
        name=body.name,
        model=_validated_model(db, body.model, user.id),
        project_id=None if project is UNSET else project,
        instructions=body.instructions or None,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


@router.patch("/sessions/{session_id}", response_model=AgentSessionResponse)
def update_session(
    session_id: uuid.UUID,
    body: AgentSessionUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSession:
    session = _owned_session(db, user, session_id)
    # A null name means nothing here, so only a real value renames.
    if "name" in body.model_fields_set and body.name is not None:
        session.name = body.name
    # Presence, not the value. A null model resets to the default, but an
    # omitted one must survive a patch that only moves the session.
    if "model" in body.model_fields_set:
        session.model = _validated_model(db, body.model, user.id)
    project = resolve_project_assignment(db, user, session.user_id, body)
    if project is not UNSET:
        session.project_id = project
    # Presence, not the value, mirroring project_id. Omitted leaves it alone,
    # null or blank clears it.
    if "instructions" in body.model_fields_set:
        session.instructions = body.instructions or None
    db.commit()
    db.refresh(session)
    return session


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> None:
    delete_agent_session(_owned_session(db, user, session_id), db)


@router.get(
    "/sessions/{session_id}/messages", response_model=list[AgentMessageResponse]
)
def list_messages(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[AgentMessage]:
    return list(_readable_session(db, user, session_id).messages)


@router.get("/sessions/{session_id}/calls/{call_id}", response_model=ToolCallDetail)
def get_tool_call(
    session_id: uuid.UUID,
    call_id: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> dict[str, Any]:
    """One stored tool call with its arguments and the whole return the model read.

    The message list carries a call's preview only; the Context tab reads
    this when a reader expands the call, a dispatch's full brief included.
    Nested agents' calls are stored the same way, so theirs resolve too.
    """
    return find_tool_call(_readable_session(db, user, session_id), call_id)


@router.get("/sessions/{session_id}/figures/{figure_id:path}")
def get_agent_figure(
    session_id: uuid.UUID,
    figure_id: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> FileResponse:
    """Serve a figure a turn stored under this session, readable like its messages.

    Sandboxed on an opaque origin so an agent-authored `<script>` in the HTML
    or SVG cannot read the app's cookies or DOM. SVG needs the same sandbox
    as HTML since a directly opened SVG runs its scripts too.
    """
    session = _readable_session(db, user, session_id)
    project = session.project
    if project is None:
        raise HTTPException(404, "Figure not found")
    path = figure_path(project, session.id, figure_id)
    if not path.is_file():
        raise HTTPException(404, "Figure not found")
    media_type = FIGURE_MEDIA[path.suffix]
    headers = {
        "Content-Disposition": "inline",
        "X-Content-Type-Options": "nosniff",
    }
    if media_type in ("text/html", "image/svg+xml"):
        headers["Content-Security-Policy"] = "sandbox allow-scripts"
    return FileResponse(path, media_type=media_type, headers=headers)


@router.post(
    "/sessions/{session_id}/figures/{figure_id}/render-failure", status_code=204
)
def report_figure_render_failure(
    session_id: uuid.UUID,
    figure_id: str,
    body: FigureRenderFailure,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> None:
    """The browser couldn't render a `figure.json`. Post an event so the next
    turn's history carries the failure. Owner only, like every other write here."""
    session = _owned_session(db, user, session_id)
    record_render_failure(db, session, figure_id, body.error)


@router.get("/sessions/{session_id}/artifacts/check")
def check_session_artifacts(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    stage: Stage = "scoping",
) -> AgentArtifactCheckResponse:
    """Run the report and tracker checks at stage, for an owner or reader.

    Registered ahead of ``/artifacts/{name}`` so check is never swallowed as
    an artifact name.
    """
    session = _readable_session(db, user, session_id)
    project = session.project
    if project is None:
        raise HTTPException(409, "Session has no project")
    run_prefixes = oracle_run_ids(db, session.id) if stage == "post-oracle" else []
    try:
        verdicts = check_artifacts(project, session.id, stage)
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    report = verdicts["report.md"]
    tracker = verdicts["tracker.yaml"]
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefixes=run_prefixes,
        report=report,
        tracker=tracker,
        passed=not report.failed and not tracker.failed,
    )


@router.get("/sessions/{session_id}/artifacts/{name}")
def get_session_artifact(
    session_id: uuid.UUID,
    name: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ArtifactContent:
    """Peek a session artifact for an owner or reader, never scaffolding it.

    Unlike the model's own back-channel read, an observer leaves no trace.
    A fresh report.md/tracker.yaml stay unwritten.
    """
    session = _readable_session(db, user, session_id)
    project = session.project
    if project is None:
        raise HTTPException(409, "Session has no project")
    try:
        content = peek_artifact(project, session.id, name)
    except ArtifactError as exc:
        raise HTTPException(404, "Unknown artifact") from exc
    if content is None:
        raise HTTPException(404, f"{name} does not exist yet")
    return ArtifactContent(name=name, content=content)


@router.get("/sessions/{session_id}/knowledge/{path:path}")
async def get_session_knowledge_document(
    session_id: uuid.UUID,
    path: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filters: Annotated[PolicyFilters, Query()],
) -> KnowledgeDocument:
    """What the session read beyond its files, for an owner or reader.

    `instructions` is the prompt text, `tools/…` a tool definition,
    `policy/…` a registry answer, the rest a knowledge base card, each
    addressed as its Context tab row is. Never fetches the knowledge base, so
    a reader leaves no trace.
    """
    session = _readable_session(db, user, session_id)
    return await session_document(
        session, path, filters, stage=session_stage(db, session)
    )


@router.get("/sessions/{session_id}/tools")
async def list_session_tools(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[ToolSpec]:
    """The tool definitions a turn of this session hands the model, at its stage."""
    session = _readable_session(db, user, session_id)
    return await session_tools(session, session_stage(db, session))


@router.get("/sessions/{session_id}/subagents")
async def list_session_subagents(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[SubagentSummary]:
    """The subagents a turn of this session can dispatch, with their tools."""
    session = _readable_session(db, user, session_id)
    return await session_subagents(session)


@router.post("/sessions/{session_id}/messages")
async def post_message(
    session_id: uuid.UUID,
    body: AgentMessageCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> TurnStartedResponse:
    """Async on purpose. turns.start needs the running event loop, and a sync
    route would execute in a threadpool thread without one. Every DB touch
    behind the refusals and the new message pair happens in `open_turn`,
    off the loop."""
    session = _owned_session(db, user, session_id)
    # open_turn resolves the assistant's capability, which may fetch the
    # provider's model list; run_in_threadpool keeps that blocking call off the
    # event loop this async route runs on.
    opened = await run_in_threadpool(open_turn, db, session, user, body.content)
    turns.start(
        session_id=session.id,
        message_id=opened.message_id,
        user_id=user.id,
        history=opened.history,
        prompt=body.content,
        project_id=session.project_id,
        workflow_url=session.project.workflow_url if session.project else None,
        workdir=project_dir(session.project) if session.project else None,
        model=session.model,
        instructions=session.instructions,
        # In local mode the back-channel dials the address the browser reached
        # the app on, since no app URL is configured there.
        app_url=str(request.base_url).rstrip("/"),
    )
    return TurnStartedResponse(message_id=opened.message_id)


@router.get("/sessions/{session_id}/events")
def stream_events(
    session_id: uuid.UUID,
    message: Annotated[uuid.UUID, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> StreamingResponse:
    """SSE for one turn. Replays the buffer, or a bare done for finished turns.

    A missing buffer with a message still marked "streaming" means the turn was
    orphaned, most likely by a process restart mid-turn: nothing will ever fill
    the buffer or move the row past "streaming" again. Self-heal it to
    "interrupted" here so a client that resumes on load gets a terminal status
    instead of re-arming the same stuck id forever. Only the owner heals it, so a
    reader who reached the session through a public project cannot write to it.
    """
    session = _readable_session(db, user, session_id)
    row = db.get(AgentMessage, message)
    if row is None or row.session_id != session_id or row.role != "assistant":
        raise HTTPException(404, "Message not found")

    buffer = turns.get_buffer(message)
    if buffer is None and row.status == "streaming" and session.user_id == user.id:
        row.status = "interrupted"
        db.commit()

    async def generate() -> AsyncIterator[str]:
        if buffer is None:
            yield "event: done\ndata: {}\n\n"
            return
        async for event in buffer.subscribe():
            yield f"event: {event.event}\ndata: {json.dumps(event.data)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/sessions/{session_id}/cancel")
async def cancel(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> dict[str, bool]:
    """Async so task.cancel() runs on the event loop that owns the task."""
    session = _owned_session(db, user, session_id)
    cancelled = any(
        turns.cancel(m.id) for m in session.messages if m.status == "streaming"
    )
    return {"cancelled": cancelled}
