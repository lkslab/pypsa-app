"""Which of the assistant's skills are in effect for a session's next turn.

The assistant is one agent, Bob, and a skill (`agent.skillset`: the study,
the playground) widens him once the model loads it with `load_skill`. The
session's own record (`AgentSession.skills`, `services/agent/skills.py`)
holds every load; this module adds what the app reads off the session's
state, so the turn request (`TurnRequest.skills`) and the Context tab agree
on it before any model call:

- the playground is in effect from the start in a session opened from the
  playground tile (its tile line has the model load the method itself);
- the study is in effect, for a session whose study began without a load,
  once specs.yaml carries a settled key or a bundle run exists, until its
  submission's networks are imported (`services/agent/handover.py` promotes
  them, `Network.source_run_id`, and drops the recorded load).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from agent.contract import PLAYGROUND_SKILL, PLAYGROUND_TILE, STUDY_SKILL
from pypsa_app.backend.models import AgentSession, Network, Run
from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.services.projects.workdir import session_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _study_closed(db: Session | None, session: AgentSession) -> bool:
    """Whether the session's study has handed its networks over."""
    if db is None:
        return False
    closed = db.scalar(
        select(Network.id)
        .join(Run, Network.source_run_id == Run.id)
        .where(Run.agent_session_id == session.id, Run.kind == "bundle")
        .limit(1)
    )
    return closed is not None


def _study_begun(db: Session | None, session: AgentSession) -> bool:
    """Whether the study has started without a load: a bundle run exists or
    specs.yaml carries a settled key."""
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
    the recorded loads, the tile and specs.yaml count."""
    skills = set(session.skills or [])
    if session.study_type == PLAYGROUND_TILE:
        skills.add(PLAYGROUND_SKILL)
    if (
        STUDY_SKILL not in skills
        and not _study_closed(db, session)
        and _study_begun(db, session)
    ):
        skills.add(STUDY_SKILL)
    return sorted(skills)
