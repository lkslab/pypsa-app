"""Assistant chat sessions. Owner-only, refusals are 404 like other resources."""

import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.models import AgentMessage, AgentSession, User, _utcnow
from pypsa_app.backend.schemas.agent import (
    AgentMessageCreate,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionResponse,
    TurnStartedResponse,
)
from pypsa_app.backend.services.agent_turns import cancel_turn, get_buffer, start_turn

router = APIRouter()


def _owned_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    session = db.get(AgentSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(404, "Session not found")
    return session


@router.get("/sessions/", response_model=list[AgentSessionResponse])
def list_sessions(
    db: Session = Depends(get_db), user: User = Depends(get_active_user)
) -> list[AgentSession]:
    return list(
        db.scalars(
            select(AgentSession)
            .where(AgentSession.user_id == user.id)
            .order_by(AgentSession.updated_at.desc())
        )
    )


@router.post("/sessions/", response_model=AgentSessionResponse, status_code=201)
def create_session(
    body: AgentSessionCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> AgentSession:
    session = AgentSession(user_id=user.id, name=body.name)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> None:
    db.delete(_owned_session(db, user, session_id))
    db.commit()


@router.get(
    "/sessions/{session_id}/messages", response_model=list[AgentMessageResponse]
)
def list_messages(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> list[AgentMessage]:
    return list(_owned_session(db, user, session_id).messages)


def _history(session: AgentSession) -> list[dict[str, str]]:
    """Prior turns as plain role and text, the payload the agent service takes."""
    history: list[dict[str, str]] = []
    for message in session.messages:
        if message.status not in {"complete"} and message.role == "assistant":
            continue
        text = "".join(
            p.get("text", "")
            for p in (message.parts or {}).get("parts", [])
            if p.get("type") == "text"
        )
        if text:
            history.append({"role": message.role, "content": text})
    return history


@router.post("/sessions/{session_id}/messages", response_model=TurnStartedResponse)
async def post_message(
    session_id: uuid.UUID,
    body: AgentMessageCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> TurnStartedResponse:
    """Async on purpose. start_turn needs the running event loop, and a sync
    route would execute in a threadpool thread without one."""
    session = _owned_session(db, user, session_id)
    streaming = any(m.status == "streaming" for m in session.messages)
    if streaming:
        raise HTTPException(409, "A turn is already running in this session")

    user_message = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": body.content}]},
    )
    assistant_message = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add_all([user_message, assistant_message])
    session.updated_at = _utcnow()
    db.commit()
    db.refresh(session)

    history = _history(session)
    start_turn(
        session_id=session.id,
        message_id=assistant_message.id,
        user_id=user.id,
        history=history,
    )
    return TurnStartedResponse(message_id=assistant_message.id)


@router.get("/sessions/{session_id}/events")
def stream_events(
    session_id: uuid.UUID,
    message: uuid.UUID = Query(),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> StreamingResponse:
    """SSE for one turn. Replays the buffer, or a bare done for finished turns.

    A missing buffer with a message still marked "streaming" means the turn was
    orphaned, most likely by a process restart mid-turn: nothing will ever fill
    the buffer or move the row past "streaming" again. Self-heal it to "error"
    here so a client that resumes on load gets a terminal status instead of
    re-arming the same stuck id forever.
    """
    _owned_session(db, user, session_id)
    buffer = get_buffer(message)

    if buffer is None:
        row = db.get(AgentMessage, message)
        orphaned = (
            row is not None
            and row.session_id == session_id
            and row.status == "streaming"
        )
        if orphaned:
            row.status = "error"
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
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> dict[str, bool]:
    """Async so task.cancel() runs on the event loop that owns the task."""
    session = _owned_session(db, user, session_id)
    cancelled = any(
        cancel_turn(m.id) for m in session.messages if m.status == "streaming"
    )
    return {"cancelled": cancelled}
