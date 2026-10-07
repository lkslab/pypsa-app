"""Title staleness: a drift check every few answered turns after a generated title.

`retitle_context` decides, from the database alone, whether a session's title
is due a check; `maybe_retitle` asks the decision model whether the
conversation has moved off the title and, when it is confident, regenerates it.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.contract import role_config
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    TitleSource,
)
from pypsa_app.backend.services.agent.client import (
    TurnEvent,
    request_decision,
    request_title,
)
from pypsa_app.backend.services.agent.session import (
    _parts_text,
    apply_generated_title,
)

if TYPE_CHECKING:
    from pypsa_app.backend.services.agent.turns import TurnBuffer

logger = logging.getLogger(__name__)

# Answered turns between checks.
RETITLE_CADENCE = 3
# Retitle when the model's p_yes is strictly above this.
RETITLE_THRESHOLD = 0.9
# Chars kept per message, and in total (well under Jev's 32k-token context).
STATE_MESSAGE_BUDGET = 1500
STATE_TOTAL_BUDGET = 24_000

_DRIFT_QUESTION = "drifted"
_DRIFT_INSTRUCTIONS = (
    "Has the conversation moved off the current title, so that the title no "
    "longer describes what the user is now working on?"
)


@dataclass(frozen=True)
class RetitleContext:
    """The drift check's input: the current title and the recent exchanges."""

    state: str


def retitle_context(db: Session, session_id: uuid.UUID) -> RetitleContext | None:
    """The state to check ``session_id``'s title against, or ``None`` when no
    check is due.

    Due means the title is GENERATED and the active COMPLETE assistant
    messages created after ``title_set_at`` are a positive multiple of
    ``RETITLE_CADENCE``. The just-persisted turn counts.
    """
    session = db.get(AgentSession, session_id)
    if (
        session is None
        or session.title_source != TitleSource.GENERATED
        or session.title_set_at is None
    ):
        return None
    messages = db.scalars(
        select(AgentMessage)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.active.is_(True),
            AgentMessage.role.in_(("user", "assistant")),
            AgentMessage.created_at > session.title_set_at,
        )
        .order_by(AgentMessage.created_at)
    ).all()
    answered = sum(
        1
        for m in messages
        if m.role == "assistant" and m.status == MessageStatus.COMPLETE
    )
    if answered == 0 or answered % RETITLE_CADENCE:
        return None

    header = f"Title: {session.name}"
    lines = [
        f"{m.role}: {text[:STATE_MESSAGE_BUDGET]}"
        for m in messages
        if (text := _parts_text(m.parts))
    ]
    total = len(header) + sum(len(line) + 1 for line in lines)
    while lines and total > STATE_TOTAL_BUDGET:
        total -= len(lines.pop(0)) + 1
    return RetitleContext(state="\n".join([header, *lines]))


def _read_context(session_id: uuid.UUID) -> RetitleContext | None:
    with new_session() as db:
        return retitle_context(db, session_id)


def _apply_title(session_id: uuid.UUID, title: str) -> str | None:
    with new_session() as db:
        return apply_generated_title(db, session_id, title)


async def maybe_retitle(
    session_id: uuid.UUID,
    project_id: uuid.UUID,
    roles: dict[str, Any],
    prompt: str,
    assistant_text: str,
    buffer: "TurnBuffer",
) -> None:
    """Retitle ``session_id`` when the decision model says the conversation
    has drifted, appending the `title` event when the write lands.

    Never fails the turn: every failure, a `DecisionError` included, is
    swallowed with a WARNING carrying the session id.
    """
    try:
        context = await asyncio.to_thread(_read_context, session_id)
        if context is None:
            return
        response = await request_decision(
            {
                "model": role_config(roles, "decision").model_dump(),
                "fallback": role_config(roles, "chat").model_dump(),
                "state": context.state,
                "questions": {
                    _DRIFT_QUESTION: {
                        "type": "noul",
                        "instructions": _DRIFT_INSTRUCTIONS,
                    }
                },
                "subject_id": str(session_id),
            }
        )
        if response["answers"][_DRIFT_QUESTION]["p_yes"] <= RETITLE_THRESHOLD:
            return
        title = await request_title(
            {
                "model": role_config(roles, "title").model_dump(),
                "user_text": prompt,
                "assistant_text": assistant_text,
                "kind": "session",
            }
        )
        applied = await asyncio.to_thread(_apply_title, session_id, title)
        if applied is None:
            return
        await buffer.append(
            TurnEvent(
                "title",
                {
                    "session_title": applied,
                    "project_name": None,
                    "project_id": str(project_id),
                },
            )
        )
    except Exception:
        logger.warning(
            "Retitle failed",
            extra={"session_id": str(session_id)},
            exc_info=True,
        )
