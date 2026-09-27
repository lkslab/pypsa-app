"""Which of the assistant's skills are in effect for a session's next turn.

The assistant is one agent, Bob, and a skill (`agent.skillset`: the study,
the playground) widens him once the model loads it with `load_capability`.
A load reaches the model's history as a tool call, which is what keeps it in
effect on later turns; this module reads the same fact off the session's
stored rows so the turn request (`TurnRequest.skills`) and the Context tab
agree on it before any model call, and so the app can close a study the
model never unloads:

- the playground stays in effect once loaded, and from the start in a
  session opened from the playground tile (its tile line has the model load
  the method itself);
- the study is in effect once loaded, or, for a session whose study began
  without a load in its history, once specs.yaml carries a settled key or a
  bundle run exists; it closes when its submission's networks are imported
  (`services/agent/handover.py` promotes them, `Network.source_run_id`), and
  only a load after that reopens it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from agent.contract import PLAYGROUND_SKILL, PLAYGROUND_TILE, STUDY_SKILL
from pypsa_app.backend.models import AgentSession, Network, Run
from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.services.projects.workdir import session_dir

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

# pydantic-ai's own tool name for loading a deferred capability.
LOAD_TOOL = "load_capability"


def _loads(session: AgentSession) -> list[tuple[datetime | None, str]]:
    """Every skill a stored assistant turn loaded, with the turn's time."""
    loads: list[tuple[datetime | None, str]] = []
    for message in session.messages:
        if message.role != "assistant" or not message.parts:
            continue
        for part in message.parts.get("parts", []):
            if part.get("type") != "tool-call" or part.get("name") != LOAD_TOOL:
                continue
            args: Any = part.get("args")
            name = args.get("id") if isinstance(args, dict) else None
            if isinstance(name, str):
                loads.append((message.created_at, name))
    return loads


def _study_closed_at(db: Session | None, session: AgentSession) -> datetime | None:
    """When the session's study last handed its networks over, if ever."""
    if db is None:
        return None
    return db.scalar(
        select(func.max(Network.created_at))
        .join(Run, Network.source_run_id == Run.id)
        .where(Run.agent_session_id == session.id, Run.kind == "bundle")
    )


def _study_begun(db: Session | None, session: AgentSession) -> bool:
    """Whether the study has started without a load in the history: a bundle
    run exists or specs.yaml carries a settled key."""
    if db is not None:
        has_run = db.scalar(
            select(Run.id)
            .where(Run.agent_session_id == session.id, Run.kind == "bundle")
            .limit(1)
        )
        if has_run is not None:
            return True
    if session.project is None or session.id is None:
        return False
    path = session_dir(session.project, session.id) / "specs.yaml"
    try:
        text = path.read_text()
    except OSError:
        return False
    return bool(settled_entries(text))


def session_skills(db: Session | None, session: AgentSession) -> list[str]:
    """The skills in effect for the session's next turn, sorted.

    Without a `db` (a session built in memory, as the observer tests do) only
    the stored loads and specs.yaml count."""
    loads = _loads(session)
    skills: set[str] = set()
    if session.study_type == PLAYGROUND_TILE or any(
        name == PLAYGROUND_SKILL for _, name in loads
    ):
        skills.add(PLAYGROUND_SKILL)
    study_loads = [at for at, name in loads if name == STUDY_SKILL]
    closed_at = _study_closed_at(db, session)
    if closed_at is None:
        if study_loads or _study_begun(db, session):
            skills.add(STUDY_SKILL)
    elif any(at is None or _naive(at) > _naive(closed_at) for at in study_loads):
        skills.add(STUDY_SKILL)
    return sorted(skills)


def _naive(at: datetime) -> datetime:
    """`at` without its zone, since sqlite hands timestamps back naive."""
    return at.replace(tzinfo=None)
