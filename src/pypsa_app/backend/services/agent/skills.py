"""The session's loaded-skill set: written when a turn persists or a study closes."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    ProjectRole,
    Run,
    Study,
    StudyRun,
)
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.networks.records import optional_network
from pypsa_app.backend.services.study.lifecycle import (
    latest_study_of,
    mark_closed,
    open_study,
    open_study_of,
)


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
    loaded: set[str] = set()
    for part in parts:
        if part.get("type") != "tool-call" or part.get("agent") is not None:
            continue
        if part.get("name") != LOAD_TOOL_NAME:
            continue
        if _was_noop(part):
            continue
        args = part.get("args")
        if isinstance(args, dict) and args.get("skill") in SKILL_NAMES:
            loaded.add(args["skill"])
    return loaded


def _locked_session(db: Session, session_id: UUID) -> AgentSession | None:
    """The session row, re-read under a row lock so skill writers serialise."""
    return db.scalars(
        select(AgentSession)
        .where(AgentSession.id == session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


def record_loads(
    db: Session,
    session_id: UUID,
    parts: list[dict[str, Any]],
    turn_started: datetime,
) -> bool:
    """Union the turn's loads into the session's current skills. Caller commits.

    True when the session's ``skills`` changed.

    Re-reads the row under a lock, and leaves `study` out when a close landed
    after the turn began: the close wins over the turn's earlier load. A loaded
    `study` opens the session's study row in the same transaction.
    """
    session = _locked_session(db, session_id)
    if session is None:
        return False
    loaded = loaded_skills(parts)
    latest = latest_study_of(db, session_id)
    if latest is not None and (
        latest.closed_at is not None and latest.closed_at >= turn_started
    ):
        loaded.discard(STUDY_SKILL)
    if STUDY_SKILL in loaded:
        open_study(db, session)
    if not loaded - set(session.skills):
        return False
    session.skills = sorted(set(session.skills) | loaded)
    return True


def invoke_skill(db: Session, session_id: UUID, skill: str) -> None:
    """Load ``skill`` and mark it user-invoked on the session. Caller commits."""
    session = _locked_session(db, session_id)
    if session is None:
        return
    if skill not in session.skills:
        session.skills = sorted({*session.skills, skill})
    if skill == STUDY_SKILL:
        open_study(db, session)
    if skill not in session.invoked_skills:
        session.invoked_skills = sorted({*session.invoked_skills, skill})


def turn_started_at(db: Session, message_id: UUID) -> datetime | None:
    """When the turn's message row was created, or None once it is gone."""
    message = db.get(AgentMessage, message_id)
    return message.created_at if message is not None else None


def close_study(db: Session, run: Run) -> None:
    """Close the run's study and drop the study skill from its session. Caller
    commits."""
    if run.study_id is None or run.agent_session_id is None:
        return
    study = db.get(Study, run.study_id)
    session = _locked_session(db, run.agent_session_id)
    if study is None or session is None:
        return
    mark_closed(db, study, run.id)
    if STUDY_SKILL in session.skills:
        session.skills = sorted(set(session.skills) - {STUDY_SKILL})
    if STUDY_SKILL in session.invoked_skills:
        session.invoked_skills = sorted(set(session.invoked_skills) - {STUDY_SKILL})


def close_study_for_run(
    db: Session, access: Access, session: AgentSession, run_id: UUID
) -> None:
    """Close the session's open study over a run that settled `pass` with a ready
    solved network. The skill drop commits."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    study = open_study_of(db, session.id)
    run = db.get(Run, run_id)
    if (
        study is None
        or run is None
        or run.project_id != project.id
        or run.study_id != study.id
    ):
        msg = "run does not belong to this study"
        raise UnprocessableError(msg)
    row = db.get(StudyRun, run_id)
    if row is None or row.verdict is None:
        msg = "the run is not settled"
        raise ConflictError(msg)
    if row.verdict != "pass":
        msg = f"the run settled {row.verdict}, only a pass closes the study"
        raise ConflictError(msg)
    solved = next(
        (entry["path"] for entry in row.verify if entry["stage"] == "solved"), None
    )
    if solved is None or optional_network(project, solved) is None:
        msg = "the run's solved verify network is not a ready record"
        raise ConflictError(msg)
    close_study(db, run)
    db.commit()
