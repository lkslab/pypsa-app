"""The session's loaded-skill set: written when a turn persists or a study closes."""

from typing import Any

from sqlalchemy.orm import Session

from agent.contract import LOAD_TOOL_NAME, STUDY_SKILL, skill_names
from pypsa_app.backend.models import AgentSession, Run


def loaded_skills(parts: list[dict[str, Any]]) -> set[str]:
    """Skills a turn's own `load_skill` calls named, delegated calls excluded."""
    known = skill_names()
    loaded: set[str] = set()
    for part in parts:
        if part.get("type") != "tool-call" or "agent" in part:
            continue
        if part.get("name") != LOAD_TOOL_NAME:
            continue
        args = part.get("args")
        if isinstance(args, dict) and args.get("skill") in known:
            loaded.add(args["skill"])
    return loaded


def record_loads(session: AgentSession, parts: list[dict[str, Any]]) -> None:
    """Union the turn's loads into the row's current skills. Caller commits."""
    loaded = loaded_skills(parts)
    if loaded - set(session.skills):
        session.skills = sorted(set(session.skills) | loaded)


def close_study(db: Session, run: Run) -> None:
    """Drop the study skill from the session that started a bundle run.

    Plain and baseline runs never close a study. Caller commits.
    """
    if run.kind != "bundle" or run.agent_session_id is None:
        return
    session = db.get(AgentSession, run.agent_session_id)
    if session is not None and STUDY_SKILL in session.skills:
        session.skills = sorted(set(session.skills) - {STUDY_SKILL})
