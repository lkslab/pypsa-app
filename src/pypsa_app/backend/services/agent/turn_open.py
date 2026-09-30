"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what every turn opener -- the interactive chat route and
the resume path -- funnels through. It inserts the new
prompt/assistant message pair and assembles a fresh ``TurnSpec`` from the
session alone (history, monitor context, project fields). It
only flushes, never commits -- each caller owns its own commit, alongside
whatever else that opener's transaction needs. ``open_interactive_turn``
layers the ordinary chat route's own pre-checks and first-message titling on
top of it and commits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import DEFAULT_SESSION_NAME, AgentMessage, utcnow
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.monitors import monitor_context
from pypsa_app.backend.services.agent.session import derive_title
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from pypsa_app.backend.services.projects.workdir import project_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession


class TurnInProgressError(DomainError):
    """Refused: another message in this session is still streaming."""

    status_code = 409


class AssistantUnavailableError(DomainError):
    """Refused: no LLM provider is configured for the caller."""

    status_code = 409


def open_spec(
    db: Session, session: AgentSession, prompt_row: AgentMessage, *, prompt: str
) -> TurnSpec:
    """Insert ``prompt_row`` and a fresh streaming assistant row, and build the
    ``TurnSpec`` that pair opens.

    Flushes only -- the caller commits, alongside whatever else its own
    transaction needs (an armed monitor, a titled session, a second message
    pair). A concurrent turn already streaming in this session hits the
    partial unique index on this flush, mapped here to ``TurnInProgressError``
    after a rollback. The caller never sees a raw ``IntegrityError``.

    The flush assigns ``prompt_row.id`` before ``monitor_context`` runs, so
    any settled monitor it claims inline is stamped with that id as its
    ``delivered_message_id`` -- this turn's own prompt is what carries the
    outcome, there is no separate resume turn coming for it.
    """
    assistant_row = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add_all([prompt_row, assistant_row])
    session.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        msg = "A turn is already running in this session"
        raise TurnInProgressError(msg) from exc
    db.refresh(session)

    project = session.project
    return TurnSpec(
        session_id=session.id,
        message_id=assistant_row.id,
        user_id=session.user_id,
        prompt=prompt,
        history=build_history(session),
        project_id=session.project_id,
        workflow_url=project.workflow_url,
        workdir=project_dir(project),
        model=session.model,
        instructions=session.instructions,
        active_agent=session.active_agent,
        study_type=session.study_type,
        monitors=monitor_context(db, session, delivered_message_id=prompt_row.id),
    )


def abandon_turn(spec: TurnSpec) -> None:
    """Settle a freshly opened turn's assistant row to ``interrupted`` after
    ``turns.start`` itself raised before ever spawning the background task.

    Opens its own session, since callers run this off the event loop
    (``run_in_threadpool``). No-op when the row is already gone or has moved
    past ``streaming`` -- a race with the turn's own persist step, however
    unlikely for a start-time failure, must never clobber a real outcome.
    """
    with new_session() as db:
        message = db.get(AgentMessage, spec.message_id)
        if message is None or message.status != "streaming":
            return
        message.status = "interrupted"
        message.completed_at = utcnow()
        db.commit()


def open_interactive_turn(db: Session, session: AgentSession, content: str) -> TurnSpec:
    """The sync block of posting a chat message: validate, persist, and hand
    back the spec ``TurnRegistry.start`` needs.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, then defers to
    ``open_spec`` for the shared insert-and-assemble core, and commits.
    """
    if agent_capability(db).state != "ready":
        msg = (
            "The assistant is not configured. Ask an admin to enable one in "
            "Admin > Models."
        )
        raise AssistantUnavailableError(msg)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": content}]},
    )
    spec = open_spec(db, session, prompt_row, prompt=content)
    db.commit()
    return spec


__all__ = [
    "AssistantUnavailableError",
    "TurnInProgressError",
    "abandon_turn",
    "open_interactive_turn",
    "open_spec",
]
