"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession

logger = logging.getLogger(__name__)


def delete_agent_session(session: AgentSession, db: Session) -> None:
    """Delete a session and its messages. The project directory is untouched."""
    db.delete(session)
    db.commit()
