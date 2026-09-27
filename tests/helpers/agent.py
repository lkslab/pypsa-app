"""Shared turn helpers for the agent tool and route tests."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai import RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from agent import tools
from agent.switching import stored_agent
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.agent.artifacts import ensure_specs
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from pypsa_app.backend.services.projects.workdir import create_session_dir
from pypsa_app.backend.utils.agent_token import mint_turn_token

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, User


_AS_GIVEN = object()


async def tool_names(deps: TurnDeps, *, agent: Any = _AS_GIVEN) -> set[str]:
    """The names of the tools the model saw for this turn's dependencies.

    The assistant agent runs as `deps.active_agent` says, or as the primary
    agent `agent` names ("bob", "study", "playground") for this call only.
    """
    saved = deps.active_agent
    if agent is not _AS_GIVEN:
        deps.active_agent = stored_agent(agent)
    try:
        model = TestModel(call_tools=[], custom_output_text="ok")
        await tools.agent.run("hi", deps=deps, model=model)
    finally:
        deps.active_agent = saved
    return {t.name for t in model.last_model_request_parameters.function_tools}


_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def backticked_tool_mentions(text: str) -> set[str]:
    """Every backticked identifier in an instruction text, tool names mostly."""
    return set(_TOOL_MENTION_RE.findall(text))


def run_context(deps: TurnDeps) -> RunContext[TurnDeps]:
    """A minimal RunContext for calling an `@agent.instructions` function directly."""
    return RunContext(deps=deps, model=TestModel(), usage=RunUsage())


def mint_turn(db: Session, user: User, project: Project) -> tuple[str, AgentSession]:
    """A session in ``project`` with one turn, plus the turn's token.

    Creates the session's dir eagerly, mirroring what the create-session route
    does, so callers see the same guarantee a real session carries.
    """
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    create_session_dir(project, session.id)
    ensure_specs(session)
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_turn_token(user.id, turn.id), session


def make_turn_spec(**overrides: Any) -> TurnSpec:
    """A `TurnSpec` with sane defaults, one keyword away from any test's edge
    case (a set model, a subagent block, project fields, ...)."""
    defaults: dict[str, Any] = {
        "session_id": uuid.uuid4(),
        "message_id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "prompt": "hi",
        "history": [],
        "project_id": uuid.uuid4(),
        "workflow_url": None,
        "workdir": Path("/data/x"),
        "model": None,
        "instructions": None,
        "active_agent": None,
        "study_type": None,
        "monitors": {"armed": [], "notes": []},
        "subagent": None,
    }
    defaults.update(overrides)
    return TurnSpec(**defaults)
