"""The session's loaded-skill set: written when a turn persists or a study closes."""

import json
from typing import Any

from sqlalchemy.orm import Session

from agent_contract.skills import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL
from pypsa_app.backend.models import AgentSession, Run


def _was_noop(part: dict[str, Any]) -> bool:
    """Whether the call's result marked the skill as already in effect."""
    try:
        result = json.loads(part.get("summary") or "")
    except ValueError:
        return False
    return isinstance(result, dict) and result.get("already") is True


def loaded_skills(parts: list[dict[str, Any]]) -> set[str]:
    """Skills a turn's own `load_skill` calls put into effect: delegated calls
    and repeats of an in-effect skill are excluded."""
    known = SKILL_NAMES
    loaded: set[str] = set()
    for part in parts:
        if part.get("type") != "tool-call" or "agent" in part:
            continue
        if part.get("name") != LOAD_TOOL_NAME:
            continue
        if _was_noop(part):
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
    """Drop the study skill from a bundle run's session. Caller commits."""
    if run.kind != "bundle" or run.agent_session_id is None:
        return
    session = db.get(AgentSession, run.agent_session_id)
    if session is not None and STUDY_SKILL in session.skills:
        session.skills = sorted(set(session.skills) - {STUDY_SKILL})
