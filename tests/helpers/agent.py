"""Shared turn helpers for the agent tool and route tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic_ai.models.test import TestModel

from agent import tools
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.utils.agent_token import mint_turn_token

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, User


async def tool_names(deps: TurnDeps) -> set[str]:
    """The names of the tools the model saw for this turn's dependencies."""
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


def mint_turn(
    db: Session, user: User, project: Project | None = None
) -> tuple[str, AgentSession]:
    """A session (optionally in a project) with one turn, plus the turn's token."""
    session = AgentSession(user_id=user.id, project_id=project.id if project else None)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), session
