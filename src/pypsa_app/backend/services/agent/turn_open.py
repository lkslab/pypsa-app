"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what every turn opener -- the interactive chat route and
the resume path -- funnels through. It inserts the new
prompt/assistant message pair and assembles a fresh ``TurnSpec`` from the
session alone (history, monitor context, project fields). It
only flushes, never commits -- each caller owns its own commit, alongside
whatever else that opener's transaction needs. ``open_interactive_turn``
layers the ordinary chat route's own pre-checks and first-message titling on
top of it and commits. ``start_turn`` runs either opener between reserving the
turn's event buffer and spawning its task.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, overload

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    MessageStatus,
    utcnow,
)
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.errors import (
    NotLastReplyError,
    TurnInProgressError,
)
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.monitors import monitor_context
from pypsa_app.backend.services.agent.session import derive_title
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from pypsa_app.backend.services.agent.versions import last_reply, text_of
from pypsa_app.backend.services.projects.workdir import project_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.services.agent.turns import TurnRegistry


logger = logging.getLogger(__name__)


class AssistantUnavailableError(DomainError):
    """Refused: no LLM provider is configured for the caller."""

    status_code = 409


def _require_ready(db: Session) -> None:
    if agent_capability(db).state != "ready":
        msg = (
            "The assistant is not configured. Ask an admin to enable one in "
            "Admin > Models."
        )
        raise AssistantUnavailableError(msg)


def open_spec(
    db: Session,
    session: AgentSession,
    prompt_row: AgentMessage,
    *,
    prompt: str,
    message_id: uuid.UUID,
) -> TurnSpec:
    """Insert ``prompt_row`` and a fresh streaming assistant row under
    ``message_id``, and build the ``TurnSpec`` that pair opens.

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
    if prompt_row.id is None:
        prompt_row.id = uuid.uuid4()
    assistant_row = AgentMessage(
        id=message_id,
        session_id=session.id,
        prompt_id=prompt_row.id,
        role="assistant",
        parts={},
        status=MessageStatus.STREAMING,
    )
    db.add_all([prompt_row, assistant_row])
    return _flush_and_assemble(db, session, prompt_row.id, prompt, message_id)


def _flush_and_assemble(
    db: Session,
    session: AgentSession,
    prompt_id: uuid.UUID,
    prompt: str,
    message_id: uuid.UUID,
) -> TurnSpec:
    """Flush the pending rows and build the spec for the turn they open.

    The streaming index trips here when a concurrent turn won the race.
    """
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
        message_id=message_id,
        user_id=session.user_id,
        prompt=prompt,
        history=build_history(session),
        project_id=session.project_id,
        workflow_url=project.workflow_url,
        workdir=project_dir(project),
        model=session.model,
        instructions=session.instructions,
        skills=tuple(session.skills),
        monitors=monitor_context(db, session, delivered_message_id=prompt_id),
    )


def open_interactive_turn(
    db: Session, session: AgentSession, content: str, message_id: uuid.UUID
) -> TurnSpec:
    """The sync block of posting a chat message: validate, persist, and hand
    back the spec ``TurnRegistry.start`` needs. ``start_turn``'s open step.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, then defers to
    ``open_spec`` for the shared insert-and-assemble core, and commits.
    """
    _require_ready(db)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": content}]},
    )
    spec = open_spec(db, session, prompt_row, prompt=content, message_id=message_id)
    db.commit()
    return spec


def open_regenerate_turn(
    db: Session, session: AgentSession, target_id: uuid.UUID, message_id: uuid.UUID
) -> TurnSpec:
    """Answer the last prompt again: deactivate ``target_id`` (the active last
    reply) and open a fresh streaming reply to the same prompt row, which is
    not duplicated. Commits; ``start_turn``'s open step.
    """
    _require_ready(db)
    if any(m.status == MessageStatus.STREAMING for m in session.messages):
        msg = "A turn is already running in this session"
        raise TurnInProgressError(msg)
    target = last_reply(session)
    if target is None or target.id != target_id or target.prompt_id is None:
        raise NotLastReplyError
    prompt_row = db.get(AgentMessage, target.prompt_id)
    if prompt_row is None:
        raise NotLastReplyError

    # Flushed alone so the old row is inactive before the new one inserts.
    target.active = False
    db.flush()
    db.add(
        AgentMessage(
            id=message_id,
            session_id=session.id,
            prompt_id=prompt_row.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
    )
    spec = _flush_and_assemble(
        db, session, prompt_row.id, text_of(prompt_row), message_id
    )
    db.commit()
    return spec


OpenFn = Callable[[uuid.UUID], TurnSpec | None]


def _settle_cancelled(message_id: uuid.UUID) -> None:
    with new_session() as db:
        settle_message(db, message_id, MessageStatus.CANCELLED)
        db.commit()


async def _start(registry: TurnRegistry, open_fn: OpenFn) -> uuid.UUID | None:
    message_id = uuid.uuid4()
    registry.reserve(message_id)
    try:
        spec = await asyncio.to_thread(open_fn, message_id)
    except Exception:
        await registry.release(message_id)
        raise
    if spec is None:
        await registry.release(message_id)
        return None
    if registry.cancel_requested(message_id):
        # A lost guard means the row went with its session, nothing to settle.
        # Past the commit, so a failure must not reach the caller's pre-commit
        # cleanup. The row stays streaming for the boot heal.
        try:
            await asyncio.to_thread(_settle_cancelled, message_id)
        except Exception:
            logger.warning(
                "Cancelled turn could not be settled",
                extra={"message_id": str(message_id)},
                exc_info=True,
            )
        finally:
            await registry.release(message_id)
        return message_id
    # No await between the cancel check and the spawn, so no cancel slips in.
    registry.start(spec)
    return message_id


@overload
async def start_turn(
    registry: TurnRegistry, open_fn: Callable[[uuid.UUID], TurnSpec]
) -> uuid.UUID: ...
@overload
async def start_turn(registry: TurnRegistry, open_fn: OpenFn) -> uuid.UUID | None: ...
async def start_turn(registry: TurnRegistry, open_fn: OpenFn) -> uuid.UUID | None:
    """Open a turn and spawn it, the one way every turn starts.

    The buffer is reserved before ``open_fn`` commits the streaming row, so a
    live row always has a buffer to tail. ``open_fn`` runs in a worker thread
    and returns None when there is nothing to open. A cancel that arrived
    during the open settles the row to cancelled and spawns nothing. Returns
    the assistant message id, None when nothing opened.

    Shielded, so a cancelled caller cannot strand a committed row without its task.
    """
    return await asyncio.shield(_start(registry, open_fn))


__all__ = [
    "AssistantUnavailableError",
    "TurnInProgressError",
    "open_interactive_turn",
    "open_regenerate_turn",
    "open_spec",
    "start_turn",
]
