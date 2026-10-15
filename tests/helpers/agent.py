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
from agent.context import TREE
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.kernel.workdir import create_session_dir
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
)
from pypsa_app.backend.services.agent.artifacts import ensure_specs
from pypsa_app.backend.services.agent.turn_spec import TurnSpec
from tests.helpers.users import add_user

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session

    from agent.deps import TurnDeps
    from pypsa_app.backend.models import User


async def tool_names(deps: TurnDeps, *, skills: Any = None) -> set[str]:
    """The names of the tools the model saw for this turn's dependencies.

    `skills` (e.g. `{"study"}`) replaces the deps' skills in effect for this
    call only; None runs the deps as given.
    """
    saved = deps.skills
    if skills is not None:
        deps.skills = set(skills)
    try:
        model = TestModel(call_tools=[], custom_output_text="ok")
        await tools.agent.run("hi", deps=deps, model=model)
    finally:
        deps.skills = saved
    return {t.name for t in model.last_model_request_parameters.function_tools}


_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def backticked_tool_mentions(text: str) -> set[str]:
    """Every backticked identifier in an instruction text but the skills' own
    names (`study`, `playground`): tool names, mostly."""
    return set(_TOOL_MENTION_RE.findall(text)) - TREE.skill_names


async def tool_description(deps: TurnDeps, name: str) -> str:
    """The description the model saw for tool `name` on this turn."""
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    (tool,) = [
        t for t in model.last_model_request_parameters.function_tools if t.name == name
    ]
    return tool.description or ""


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
    return mint_scoped_credential(user.id, project.id, turn.id, kind="turn"), session


def make_turn_spec(**overrides: Any) -> TurnSpec:
    """A `TurnSpec` with sane defaults, one keyword away from any test's edge
    case (a set model, project fields, ...)."""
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
        "skills": (),
        "study_type": None,
        "invoked_skills": (),
        "monitors": {"armed": [], "notes": []},
    }
    defaults.update(overrides)
    return TurnSpec(**defaults)


def seed_first_exchange_session(
    db: Session,
    user_text: str = "What is the peak load?",
    *,
    project_name_is_default: bool = False,
) -> tuple[User, AgentSession, AgentMessage]:
    """A session shaped exactly like a fresh first exchange: one user message
    then a streaming assistant message, still under its app-set default name."""
    user = add_user(db)
    project = Project(name="p", name_is_default=project_name_is_default)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(
        user_id=user.id, name=DEFAULT_SESSION_NAME, project_id=project.id
    )
    db.add(session)
    db.flush()
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": user_text}]},
        )
    )
    reply = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(reply)
    db.commit()
    return user, session, reply


def capture_turn_specs(monkeypatch: pytest.MonkeyPatch) -> list[TurnSpec]:
    """Record every spec `start_turn` hands over, in order, and run no turn.

    Replaces the request build and the hand-off to the agent, so the opened
    rows are real and the agent is never reached.
    """
    from pypsa_app.backend.services.agent import turn_open

    captured: list[TurnSpec] = []

    def _build(db: object, spec: TurnSpec, **kwargs: Any) -> Any:
        captured.append(spec)

    async def _start(request: object) -> None:
        return None

    monkeypatch.setattr(turn_open, "build_turn_request", _build)
    monkeypatch.setattr(turn_open, "start_agent_turn", _start)
    return captured


STUDY_HEADINGS = ("## Scoping", "## Pre-bundle", "## Post-oracle")


def study_sections(body: str) -> dict[str, str]:
    """Split the study body on its `## ` headings; "" holds the preamble."""
    sections: dict[str, list[str]] = {"": []}
    current = ""
    for line in body.split("\n"):
        if line.startswith("## "):
            current = line
            sections[current] = []
        else:
            sections[current].append(line)
    return {k: "\n".join(v) for k, v in sections.items()}
