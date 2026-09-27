"""Assistant chat sessions. Private to their creator, everyone else including
admins gets 404 on the ordinary routes. A project's other members and
editors reach a session's project-scoped side effects through the back
channel instead, gated by role rather than ownership."""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_db,
    get_turn_registry,
    resolve_access,
    resolve_body_project,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    ProjectRole,
    User,
    utcnow,
)
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import (
    AgentActivate,
    AgentArtifactCheckResponse,
    AgentMessageCreate,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionResponse,
    AgentSessionUpdate,
    TurnStartedResponse,
)
from pypsa_app.backend.schemas.artifacts import ArtifactContent
from pypsa_app.backend.services.agent.artifacts import (
    check_artifacts,
    latest_bundle_run_id,
    peek_artifact,
)
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.figures import FIGURE_MEDIA, figure_path
from pypsa_app.backend.services.agent.monitors import active_monitors
from pypsa_app.backend.services.agent.session import (
    activate_agent as activate_agent_service,
)
from pypsa_app.backend.services.agent.session import (
    agent_option_rows,
    cancel_session_turns,
    delete_agent_session,
    live_message_ids,
)
from pypsa_app.backend.services.agent.session_report import bound_report_id
from pypsa_app.backend.services.agent.turn_open import (
    abandon_turn,
    open_interactive_turn,
)
from pypsa_app.backend.services.agent.turns import TurnRegistry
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
    armed/pending monitors, its live message if any, and the primary
    agents the caller may switch it to.
    """
    response = AgentSessionResponse.model_validate(session)
    response.monitors = active_monitors(db, [session.id]).get(session.id, [])
    response.live_message_id = live_message_ids(db, [session.id]).get(session.id)
    response.agent_options = agent_option_rows()
    return response


@router.get("/sessions/")
def list_sessions(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filter_q: Annotated[str | None, Query(description="JSON filter AST")] = None,
    parent_message: Annotated[
        uuid.UUID | None,
        Query(description="List this message's child sessions instead"),
    ] = None,
) -> list[AgentSessionResponse]:
    query = select(AgentSession).where(AgentSession.user_id == user.id)
    if parent_message is None:
        query = query.where(AgentSession.parent_message_id.is_(None))
    else:
        query = query.where(AgentSession.parent_message_id == parent_message)
    query = apply_filter_to_query(
        query,
        filter_q,
        {"project": FieldSpec(AgentSession.project_id, project_coercer)},
    )
    sessions = list(db.scalars(query.order_by(AgentSession.updated_at.desc())))
    session_ids = [s.id for s in sessions]
    monitors_by_session = active_monitors(db, session_ids)
    live_ids = live_message_ids(db, session_ids)
    options = agent_option_rows()
    responses = []
    for session in sessions:
        response = AgentSessionResponse.model_validate(session)
        response.monitors = monitors_by_session.get(session.id, [])
        response.live_message_id = live_ids.get(session.id)
        response.agent_options = options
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
    session = AgentSession(
        user_id=user.id,
        name=body.name,
        model=_validated_model(db, body.model),
        project_id=project.id,
        instructions=body.instructions or None,
        report_id=report_id,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    create_session_dir(project, session.id)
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


@router.post("/sessions/{session_id}/activate-agent")
def activate_agent(
    session_id: uuid.UUID,
    body: AgentActivate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    """Deterministic, app-called activation (e.g. the composer's `/study`
    control), never routed through the model. Switches to any known primary
    agent and stays active until switched again, so re-activating the same
    agent is an idempotent no-op.
    """
    session = _own_session(db, user, session_id)
    activate_agent_service(db, session, body.agent)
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
    for message in session.messages:
        response = AgentMessageResponse.model_validate(message)
        # ratings_for_session only ever carries values RatingRequest wrote,
        # always 1 or -1; the dict's plain `int` is the DB column's own type.
        response.rating = cast("Literal[1, -1] | None", ratings.get(message.id))
        responses.append(response)
    return responses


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


@router.get("/sessions/{session_id}/artifacts/check")
def check_session_artifacts(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    stage: Stage = "scoping",
) -> AgentArtifactCheckResponse:
    """Run the report and tracker checks at stage, owner only.

    Registered ahead of ``/artifacts/{name}`` so check is never swallowed as
    an artifact name.
    """
    session = _own_session(db, user, session_id)
    run_prefix = (
        latest_bundle_run_id(db, session.id) if stage == "post-oracle" else None
    )
    verdicts = check_artifacts(db, session, stage)
    report = verdicts["report.md"]
    tracker = verdicts["tracker.yaml"]
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefix=run_prefix,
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
    """Peek a session artifact, owner only, never scaffolding it.

    Unlike the model's own back-channel read, an observer leaves no trace.
    A fresh report.md/tracker.yaml stay unwritten.
    """
    session = _own_session(db, user, session_id)
    content = peek_artifact(db, session, name)
    return ArtifactContent(name=name, content=content)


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
    # fetch the provider's model list. run_in_threadpool keeps that blocking
    # call off the event loop this async route runs on.
    spec = await run_in_threadpool(open_interactive_turn, db, session, body.content)
    try:
        turns.start(spec)
    except Exception:
        logger.warning(
            "Interactive turn start failed, settling assistant row to interrupted",
            extra={"message_id": str(spec.message_id)},
            exc_info=True,
        )
        await run_in_threadpool(abandon_turn, spec)
        raise
    return TurnStartedResponse(message_id=spec.message_id)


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
    instead of re-arming the same stuck id forever.
    """
    _own_session(db, user, session_id)
    row = db.get(AgentMessage, message)
    if row is None or row.session_id != session_id or row.role != "assistant":
        raise HTTPException(404, "Message not found")

    buffer = turns.get_buffer(message)
    if buffer is None and row.status == "streaming":
        row.status = "interrupted"
        row.completed_at = utcnow()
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
    session = _own_session(db, user, session_id)
    cancelled = cancel_session_turns(db, session, turns)
    return {"cancelled": cancelled}
