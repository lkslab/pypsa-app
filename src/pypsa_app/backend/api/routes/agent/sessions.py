"""Assistant chat sessions. Private to their creator, everyone else including
admins gets 404 on the ordinary routes. A project's other members and
editors reach a session's project-scoped side effects through the back
channel instead, gated by role rather than ownership."""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.contract import PLAYGROUND_SKILL, PLAYGROUND_TILE, ToolSpec
from pypsa_app.backend.api.deps import (
    get_active_user,
    get_db,
    get_turn_registry,
    resolve_access,
    resolve_body_project,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    ProjectRole,
    TitleSource,
    User,
)
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import (
    ActiveVersionRequest,
    AgentArtifactCheckResponse,
    AgentMessageCreate,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionResponse,
    AgentSessionUpdate,
    FigureRenderFailure,
    ToolCallDetail,
    TurnStartedResponse,
)
from pypsa_app.backend.schemas.artifacts import ArtifactContent
from pypsa_app.backend.services.agent.artifacts import (
    ArtifactError,
    check_artifacts,
    ensure_specs,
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
from pypsa_app.backend.services.agent.monitors import active_monitors
from pypsa_app.backend.services.agent.session import (
    cancel_session_turns,
    delete_agent_session,
    find_tool_call,
    live_message_ids,
    validate_study_type,
)
from pypsa_app.backend.services.agent.session_report import bound_report_id
from pypsa_app.backend.services.agent.stage import session_stage
from pypsa_app.backend.services.agent.turn_open import (
    open_interactive_turn,
    open_regenerate_turn,
    start_turn,
)
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.services.agent.versions import (
    active_messages,
    set_active_version,
    version_fields,
)
from pypsa_app.backend.services.feedback import ratings_for_session
from pypsa_app.backend.services.projects.workdir import create_session_dir

logger = logging.getLogger(__name__)

router = APIRouter()


def _own_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    """The session, 404 unless the caller created it.

    Ownership is private even to an admin. Admin listing and delete live in
    ``routes/admin/sessions.py`` instead.
    """
    session = db.get(AgentSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(404, "Session not found")
    return session


def _validated_model(db: Session, model: str | None) -> str | None:
    if model is not None and model not in agent_capability(db).models:
        raise HTTPException(422, "Model is not in the allowed list")
    return model


def _session_response(db: Session, session: AgentSession) -> AgentSessionResponse:
    """One session's full response.

    Adds to the ORM fields what only the route knows, its currently
    armed/pending monitors and its live message if any.
    """
    response = AgentSessionResponse.model_validate(session)
    response.monitors = active_monitors(db, [session.id]).get(session.id, [])
    response.live_message_id = live_message_ids(db, [session.id]).get(session.id)
    return response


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
    session_ids = [s.id for s in sessions]
    monitors_by_session = active_monitors(db, session_ids)
    live_ids = live_message_ids(db, session_ids)
    responses = []
    for session in sessions:
        response = AgentSessionResponse.model_validate(session)
        response.monitors = monitors_by_session.get(session.id, [])
        response.live_message_id = live_ids.get(session.id)
        responses.append(response)
    return responses


@router.get("/sessions/{session_id}")
def get_session(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    session = _own_session(db, user, session_id)
    return _session_response(db, session)


@router.post("/sessions/", status_code=201)
def create_session(
    body: AgentSessionCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    """Create a session in ``body.project_id``, which requires EDITOR there.

    A viewer of it gets 403, a stranger's project id gets 404, both before
    ``body.report_id`` is looked at, so a viewer never learns whether a
    report id is valid.

    A set ``report_id`` is validated against the resolved project and bound
    to the new session. A report from another project or an unknown id both
    get the same 404.
    """
    project = resolve_body_project(
        db, user, body.project_id, ProjectRole.EDITOR, request=request
    )
    report_id = (
        bound_report_id(db, project, body.report_id)
        if body.report_id is not None
        else None
    )
    study_type = validate_study_type(body.study_type)
    session = AgentSession(
        user_id=user.id,
        name=body.name,
        title_source=(
            TitleSource.DERIVED
            if body.name == DEFAULT_SESSION_NAME
            else TitleSource.USER
        ),
        model=_validated_model(db, body.model),
        project_id=project.id,
        instructions=body.instructions or None,
        study_type=study_type,
        # The playground tile puts its skill in effect from the first turn.
        skills=[PLAYGROUND_SKILL] if study_type == PLAYGROUND_TILE else [],
        report_id=report_id,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    create_session_dir(project, session.id)
    ensure_specs(session)
    return _session_response(db, session)


@router.patch("/sessions/{session_id}")
def update_session(
    session_id: uuid.UUID,
    body: AgentSessionUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    session = _own_session(db, user, session_id)
    # A null name means nothing here, so only a real value renames.
    if "name" in body.model_fields_set and body.name is not None:
        session.name = body.name
        session.title_source = TitleSource.USER
    # Presence, not the value. A null model resets to the default, but an
    # omitted one must survive a patch that only renames or edits instructions.
    if "model" in body.model_fields_set:
        session.model = _validated_model(db, body.model)
    # Presence, not the value, mirroring model. Omitted leaves it alone, null
    # or blank clears it.
    if "instructions" in body.model_fields_set:
        session.instructions = body.instructions or None
    db.commit()
    db.refresh(session)
    return _session_response(db, session)


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> None:
    """Async so task.cancel() runs on the event loop that owns the task,
    same reason as the cancel route above."""
    delete_agent_session(_own_session(db, user, session_id), db, turns)


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[AgentMessageResponse]:
    """The session's messages, each carrying the caller's own rating if any.

    In local mode ``ratings_for_session`` returns an empty dict (no
    ``Feedback`` row can exist there), so no mode branch is needed.
    """
    session = _own_session(db, user, session_id)
    ratings = ratings_for_session(db, user, session_id)
    responses = []
    versions = version_fields(session)
    for message in active_messages(session):
        response = AgentMessageResponse.model_validate(message)
        response.rating = ratings.get(message.id)
        if message.id in versions:
            response.version_index, response.version_count = versions[message.id]
        responses.append(response)
    return responses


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
    return find_tool_call(_own_session(db, user, session_id), call_id)


@router.get("/sessions/{session_id}/figures/{figure_id:path}")
def get_agent_figure(
    session_id: uuid.UUID,
    figure_id: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> FileResponse:
    """Serve a figure a turn stored under this session, owner only like its messages.

    Sandboxed on an opaque origin so an agent-authored `<script>` in the HTML
    or SVG cannot read the app's cookies or DOM. SVG needs the same sandbox
    as HTML since a directly opened SVG runs its scripts too.
    """
    session = _own_session(db, user, session_id)
    path = figure_path(session.project, session.id, figure_id)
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
    session = _own_session(db, user, session_id)
    record_render_failure(db, session, figure_id, body.error)


@router.get("/sessions/{session_id}/artifacts/check")
def check_session_artifacts(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    stage: Stage = "scoping",
) -> AgentArtifactCheckResponse:
    """Run the specs check at stage, owner only.

    Registered ahead of ``/artifacts/{name}`` so check is never swallowed as
    an artifact name.
    """
    session = _own_session(db, user, session_id)
    run_prefixes = oracle_run_ids(db, session.id) if stage == "post-oracle" else []
    try:
        specs = check_artifacts(session, stage)
    except ArtifactError as exc:
        raise HTTPException(422, str(exc)) from exc
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefixes=run_prefixes,
        specs=specs,
        passed=not specs.failed,
    )


@router.get("/sessions/{session_id}/artifacts/{name}")
def get_session_artifact(
    session_id: uuid.UUID,
    name: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ArtifactContent:
    """Peek a session artifact, owner only, never scaffolding it.

    Unlike the model's own back-channel read, an observer leaves no trace.
    A fresh specs.yaml stays unwritten.
    """
    session = _own_session(db, user, session_id)
    content = peek_artifact(session, name)
    return ArtifactContent(name=name, content=content)


@router.get("/sessions/{session_id}/knowledge/{path:path}")
async def get_session_knowledge_document(
    session_id: uuid.UUID,
    path: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filters: Annotated[PolicyFilters, Query()],
) -> KnowledgeDocument:
    """What the session read beyond its files, for the owner.

    `instructions` is the prompt text, `tools/…` a tool definition,
    `policy/…` a registry answer, the rest a knowledge base card, each
    addressed as its Context tab row is. Never fetches the knowledge base, so
    a reader leaves no trace.
    """
    session = _own_session(db, user, session_id)
    return await session_document(
        db, session, path, filters, stage=session_stage(db, session)
    )


@router.get("/sessions/{session_id}/tools")
async def list_session_tools(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[ToolSpec]:
    """The tool definitions a turn of this session hands the model, at its stage."""
    session = _own_session(db, user, session_id)
    return await session_tools(db, session, session_stage(db, session))


@router.get("/sessions/{session_id}/subagents")
async def list_session_subagents(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[SubagentSummary]:
    """The subagents a turn of this session can dispatch, with their tools."""
    session = _own_session(db, user, session_id)
    return await session_subagents(db, session)


@router.post("/sessions/{session_id}/messages")
async def post_message(
    session_id: uuid.UUID,
    body: AgentMessageCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> TurnStartedResponse:
    """Async on purpose. start_turn needs the running event loop, and a sync
    route would execute in a threadpool thread without one. Every DB touch
    behind the refusals and the new message pair happens in
    `open_interactive_turn`, off the loop.

    Starting a turn demands EDITOR on the session's project, not just
    ownership. A caller demoted to viewer since the session was created still
    owns the session but gets 403 here."""
    session = _own_session(db, user, session_id)
    resolve_access(
        user,
        session.project,
        ProjectRole.EDITOR,
        not_found="Session not found",
        request=request,
    )
    # open_interactive_turn resolves the assistant's capability, which may
    # fetch the provider's model list. start_turn runs it in a worker thread,
    # off the event loop this async route runs on.
    message_id = await start_turn(
        turns, partial(open_interactive_turn, db, session, body.content)
    )
    return TurnStartedResponse(message_id=message_id)


@router.post("/sessions/{session_id}/messages/{message_id}/regenerate")
async def regenerate_message(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> TurnStartedResponse:
    """Answer the session's last prompt again as a new version of its last
    reply. Async for the same reason as `post_message`."""
    session = _own_session(db, user, session_id)
    resolve_access(
        user,
        session.project,
        ProjectRole.EDITOR,
        not_found="Session not found",
        request=request,
    )
    new_id = await start_turn(
        turns, partial(open_regenerate_turn, db, session, message_id)
    )
    return TurnStartedResponse(message_id=new_id)


@router.put(
    "/sessions/{session_id}/messages/{message_id}/active-version", status_code=204
)
def put_active_version(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    body: ActiveVersionRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> Response:
    """Switch the last reply to its ``body.index``-th completed version."""
    session = _own_session(db, user, session_id)
    resolve_access(
        user,
        session.project,
        ProjectRole.EDITOR,
        not_found="Session not found",
        request=request,
    )
    set_active_version(db, session, message_id, body.index)
    return Response(status_code=204)


@router.get("/sessions/{session_id}/events")
def stream_events(
    session_id: uuid.UUID,
    message: Annotated[uuid.UUID, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> StreamingResponse:
    """SSE for one turn. Replays the buffer, or a bare done without one.

    A live row always has a buffer, reserved before the row commits, so no
    buffer means a finished turn or a restart orphan the boot heal settles.
    """
    _own_session(db, user, session_id)
    row = db.get(AgentMessage, message)
    if row is None or row.session_id != session_id or row.role != "assistant":
        raise HTTPException(404, "Message not found")

    buffer = turns.get_buffer(message)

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
    session = _own_session(db, user, session_id)
    cancelled = cancel_session_turns(session, turns)
    return {"cancelled": cancelled}
