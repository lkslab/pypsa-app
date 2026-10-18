"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what every turn opener -- the interactive chat route and
the resume path -- funnels through. It inserts the new
prompt/assistant message pair and assembles a fresh ``TurnSpec`` from the
session alone (history, monitor context, project fields). It
only flushes, never commits -- each caller owns its own commit, alongside
whatever else that opener's transaction needs. ``open_interactive_turn``
layers the ordinary chat route's own pre-checks and first-message titling on
top of it and commits. ``start_turn`` runs either opener, then hands the
turn to the agent.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, overload

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    MessageStatus,
    Project,
    utcnow,
)
from pypsa_app.backend.schemas.agent import TurnStartedResponse
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.client import start_agent_turn
from pypsa_app.backend.services.agent.errors import (
    AgentServiceError,
    NotLastReplyError,
    TurnInProgressError,
)
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.monitors import monitor_context
from pypsa_app.backend.services.agent.session import derive_title
from pypsa_app.backend.services.agent.skills import invoke_skill
from pypsa_app.backend.services.agent.turn_ingest import fail_turn
from pypsa_app.backend.services.agent.turn_spec import (
    TurnRequest,
    TurnSpec,
    build_turn_request,
)
from pypsa_app.backend.services.agent.versions import (
    last_prompt,
    last_reply,
    prompt_text,
)
from pypsa_app.backend.services.projects.workflow import workflow_status

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agent_contract.skills import SkillName
    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.schemas.project import WorkflowStatusResponse
    from pypsa_app.backend.services.agent.turn_log import TurnLog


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
    skill: str | None = None,
) -> TurnSpec:
    """Insert ``prompt_row`` and a fresh streaming assistant row under
    ``message_id``, and build the ``TurnSpec`` that pair opens.

    Flushes only -- the caller commits, alongside whatever else its own
    transaction needs (an armed monitor, a titled session, a second message
    pair). A concurrent turn already streaming in this session hits the
    partial unique index on this flush, mapped here to ``TurnInProgressError``
    after a rollback. The caller never sees a raw ``IntegrityError``.

    A ``skill`` is invoked after the flush, so the session row locks after the
    message rows, as finalize does.

    ``prompt_row.id`` is assigned up front, before ``monitor_context`` runs, so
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
        heartbeat_at=db_now(),
    )
    db.add_all([prompt_row, assistant_row])
    return _flush_and_assemble(
        db, session, prompt_row.id, prompt, message_id, skill=skill
    )


def _flush_and_assemble(
    db: Session,
    session: AgentSession,
    prompt_id: uuid.UUID,
    prompt: str,
    message_id: uuid.UUID,
    skill: str | None = None,
) -> TurnSpec:
    """Flush the pending rows and build the spec for the turn they open.

    The streaming index trips here when a concurrent turn won the race.
    """
    session.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise TurnInProgressError from exc
    if skill is not None:
        invoke_skill(db, session.id, skill)
        db.flush()  # the refresh below would discard the pending mark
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
        study_type=session.study_type,
        invoked_skills=tuple(session.invoked_skills),
        monitors=monitor_context(db, session, delivered_message_id=prompt_id),
    )


def open_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    message_id: uuid.UUID,
    skill: str | None = None,
) -> TurnSpec:
    """The sync block of posting a chat message: validate, persist, and hand
    back the spec the agent request is built from. ``start_turn``'s open step.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, then defers to
    ``open_spec`` for the shared insert-and-assemble core, and commits.
    """
    _require_ready(db)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    parts: list[dict[str, str]] = []
    if skill is not None:
        parts.append({"type": "skill", "name": skill})
    if content.strip() or skill is None:
        parts.append({"type": "text", "text": content})
    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": parts},
    )
    spec = open_spec(
        db,
        session,
        prompt_row,
        prompt=prompt_text(prompt_row),
        message_id=message_id,
        skill=skill,
    )
    db.commit()
    return spec


def open_regenerate_turn(
    db: Session, session: AgentSession, target_id: uuid.UUID, message_id: uuid.UUID
) -> TurnSpec:
    """Deactivate the last reply and open a new streaming reply to its prompt."""
    _require_ready(db)
    if any(m.status == MessageStatus.STREAMING for m in session.messages):
        raise TurnInProgressError
    target = last_reply(session)
    if target is None or target.id != target_id or target.prompt_id is None:
        raise NotLastReplyError
    prompt_row = last_prompt(session)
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
            heartbeat_at=db_now(),
        )
    )
    spec = _flush_and_assemble(
        db, session, prompt_row.id, prompt_text(prompt_row), message_id
    )
    db.commit()
    return spec


OpenFn = Callable[[uuid.UUID], TurnSpec | None]


def _build_request(
    spec: TurnSpec, workflow: WorkflowStatusResponse | None
) -> TurnRequest:
    with new_session() as db:
        return build_turn_request(db, spec, workflow=workflow)


async def _workflow_state(project_id: uuid.UUID) -> WorkflowStatusResponse | None:
    """The project's workflow status for the turn payload, None without a row.

    Async where ``_build_request`` is not: a checkout that has not landed is
    read off the latest clone flow run, which only Prefect's client knows.
    Best effort, a failed read leaves the turn reading `absent` rather than
    failing it.
    """

    def _load() -> Project | None:
        with new_session() as db:
            return db.get(Project, project_id)

    project = await asyncio.to_thread(_load)
    if project is None:
        return None
    try:
        return await workflow_status(project)
    except Exception:
        logger.warning(
            "Could not read the workflow status for a turn",
            exc_info=True,
            extra={"project_id": str(project_id)},
        )
        return None


async def _hand_over(log: TurnLog, spec: TurnSpec) -> None:
    """Build the wire request and hand it to the agent, settling the committed
    row ERROR when either fails: nothing else would ever push for it.

    The workflow state is read here, when the turn starts, so a resumed turn
    sees the clone as it stands now.
    """
    message_id = spec.message_id
    try:
        workflow = await _workflow_state(spec.project_id)
        request = await asyncio.to_thread(_build_request, spec, workflow)
        await start_agent_turn(request)
    except AgentServiceError as e:
        await _fail_quietly(log, message_id, "service", e.detail)
    except Exception as e:
        logger.exception(
            "Agent turn failed to start", extra={"message_id": str(message_id)}
        )
        await _fail_quietly(
            log, message_id, "internal", f"{type(e).__name__}: {e}"[:500]
        )


async def _fail_quietly(
    log: TurnLog, message_id: uuid.UUID, kind: str, message: str
) -> None:
    """``fail_turn`` that cannot lose the committed row's id to its own failure
    (the reaper settles a row it could not)."""
    try:
        await fail_turn(log, message_id, kind, message)
    except Exception:
        logger.warning(
            "Failed to settle agent turn that never started",
            extra={"message_id": str(message_id)},
            exc_info=True,
        )


async def _start(log: TurnLog, open_fn: OpenFn) -> uuid.UUID | None:
    message_id = uuid.uuid4()
    spec = await asyncio.to_thread(open_fn, message_id)
    if spec is None:
        return None
    await _hand_over(log, spec)
    return message_id


@overload
async def start_turn(
    log: TurnLog, open_fn: Callable[[uuid.UUID], TurnSpec]
) -> uuid.UUID: ...
@overload
async def start_turn(log: TurnLog, open_fn: OpenFn) -> uuid.UUID | None: ...
async def start_turn(log: TurnLog, open_fn: OpenFn) -> uuid.UUID | None:
    """Open a turn and hand it to the agent, the one way every turn starts.

    ``open_fn`` runs in a worker thread and commits the streaming row, or
    returns None when there is nothing to open. The agent then runs the turn
    detached and pushes its events back. A failure after the commit settles the
    row ERROR through ``fail_turn``. Returns the assistant message id, None
    when nothing opened.

    Shielded, so a cancelled caller cannot strand a committed row that never
    reached the agent.
    """
    return await asyncio.shield(_start(log, open_fn))


async def start_interactive_turn(
    log: TurnLog,
    db: Session,
    session: AgentSession,
    content: str,
    *,
    skill: SkillName | None,
) -> TurnStartedResponse:
    """Post a chat message and start its turn, off the event loop."""
    message_id = await start_turn(
        log, partial(open_interactive_turn, db, session, content, skill=skill)
    )
    return TurnStartedResponse(message_id=message_id)


async def start_regenerate_turn(
    log: TurnLog, db: Session, session: AgentSession, message_id: uuid.UUID
) -> TurnStartedResponse:
    """Answer the session's last prompt again and start the new reply's turn."""
    new_id = await start_turn(
        log, partial(open_regenerate_turn, db, session, message_id)
    )
    return TurnStartedResponse(message_id=new_id)


__all__ = [
    "AssistantUnavailableError",
    "TurnInProgressError",
    "open_interactive_turn",
    "open_regenerate_turn",
    "open_spec",
    "start_interactive_turn",
    "start_regenerate_turn",
    "start_turn",
]
