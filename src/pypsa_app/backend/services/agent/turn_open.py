"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what every turn opener -- the interactive chat route, the
resume path, and subagent dispatch -- funnels through: it inserts the new
prompt/assistant message pair and assembles a fresh ``TurnSpec`` from the
session alone (history, monitor context, subagent block, project fields). It
only flushes, never commits -- each caller owns its own commit, alongside
whatever else that opener's transaction needs. ``open_interactive_turn``
layers the ordinary chat route's own pre-checks and first-message titling on
top of it and commits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import DEFAULT_SESSION_NAME, AgentMessage, utcnow
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.errors import SubagentSessionError
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.monitors import monitor_context
from pypsa_app.backend.services.agent.session import derive_title
from pypsa_app.backend.services.agent.subagents import subagent_block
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
    after a rollback; the caller never sees a raw ``IntegrityError``.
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
        active_skill=session.active_skill,
        monitors=monitor_context(db, session),
        subagent=subagent_block(db, session),
    )


def open_interactive_turn(db: Session, session: AgentSession, content: str) -> TurnSpec:
    """The sync block of posting a chat message: validate, persist, and hand
    back the spec ``TurnRegistry.start`` needs.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, then defers to
    ``open_spec`` for the shared insert-and-assemble core, and commits.

    Refuses a subagent's own child session outright: the resume path that
    carries its monitor's outcome to the parent never goes through here, so a
    posted user message on one is never legitimate.
    """
    if session.subagent_name is not None:
        msg = "This session belongs to a subagent and is read-only."
        raise SubagentSessionError(msg)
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
    "open_interactive_turn",
    "open_spec",
]
