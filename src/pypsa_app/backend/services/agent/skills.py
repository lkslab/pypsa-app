"""The session's loaded-skill set: written when a turn persists or a study closes."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    ProjectRole,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.policy import Access, require
from pypsa_app.backend.referee.specs import settled_value
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL
from pypsa_app.backend.services.agent.artifacts import (
    ArtifactNotFoundError,
    peek_artifact,
)
from pypsa_app.backend.services.networks.store import optional_network


class RunNotInProjectError(DomainError):
    """The run named on a close is missing or belongs to another project."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("run does not belong to this project")


class StudyNotClosableError(DomainError):
    """The run is not a completed bundle run with a session to close."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__("only a completed bundle run's study can be closed")


class SolvedNetworkMissingError(DomainError):
    """specs.yaml does not settle `solved_network` to a ready network."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__(
            "specs.yaml must settle solved_network to the project-relative path of "
            "a ready network, as the networks listing shows it, before the study "
            "can close"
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
) -> None:
    """Union the turn's loads into the session's current skills. Caller commits.

    Re-reads the row under a lock, and leaves `study` out when a close landed
    after the turn began: the close wins over the turn's earlier load.
    """
    session = _locked_session(db, session_id)
    if session is None:
        return
    loaded = loaded_skills(parts)
    if session.study_closed_at is not None and session.study_closed_at >= turn_started:
        loaded.discard(STUDY_SKILL)
    if loaded - set(session.skills):
        session.skills = sorted(set(session.skills) | loaded)


def invoke_skill(db: Session, session_id: UUID, skill: str) -> None:
    """Load ``skill`` and mark it user-invoked on the session. Caller commits."""
    session = _locked_session(db, session_id)
    if session is None:
        return
    if skill not in session.skills:
        session.skills = sorted({*session.skills, skill})
    if skill not in session.invoked_skills:
        session.invoked_skills = sorted({*session.invoked_skills, skill})


def turn_started_at(db: Session, message_id: UUID) -> datetime | None:
    """When the turn's message row was created, or None once it is gone."""
    message = db.get(AgentMessage, message_id)
    return message.created_at if message is not None else None


def close_study(db: Session, run: Run) -> None:
    """Drop the study skill from a bundle run's session. Caller commits."""
    if run.kind != "bundle" or run.agent_session_id is None:
        return
    session = _locked_session(db, run.agent_session_id)
    if session is None:
        return
    session.study_closed_at = utcnow()
    if STUDY_SKILL in session.skills:
        session.skills = sorted(set(session.skills) - {STUDY_SKILL})
    if STUDY_SKILL in session.invoked_skills:
        session.invoked_skills = sorted(set(session.invoked_skills) - {STUDY_SKILL})


def _specs_text(session: AgentSession) -> str:
    """specs.yaml as written so far, empty when the session never wrote one."""
    try:
        return peek_artifact(session, "specs.yaml").content
    except ArtifactNotFoundError:
        return ""


def close_study_for_run(db: Session, access: Access, run_id: UUID) -> None:
    """Close a completed bundle run's study once its session settled `solved_network`.

    The settled value must be a ready network in the project; the skill drop
    commits.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    run = db.get(Run, run_id)
    if run is None or run.project_id != project.id:
        raise RunNotInProjectError
    if (
        run.kind != "bundle"
        or run.status != RunStatus.COMPLETED
        or run.agent_session_id is None
    ):
        raise StudyNotClosableError
    session = db.get(AgentSession, run.agent_session_id)
    if session is None:
        raise StudyNotClosableError
    path = settled_value(_specs_text(session), "solved_network")
    if not isinstance(path, str) or optional_network(project, path) is None:
        raise SolvedNetworkMissingError
    close_study(db, run)
    db.commit()
