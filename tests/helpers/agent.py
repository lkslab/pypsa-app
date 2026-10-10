"""Shared turn helpers for the agent tool and route tests."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai import RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from agent import tools
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.kernel.workdir import create_session_dir
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.agent.turn_spec import TurnSpec

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, User


async def tool_names(deps: TurnDeps) -> set[str]:
    """The names of the tools the model saw for this turn's dependencies."""
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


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
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_scoped_credential(user.id, project.id, turn.id), session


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
        "monitors": {"armed": [], "notes": []},
    }
    defaults.update(overrides)
    return TurnSpec(**defaults)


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
