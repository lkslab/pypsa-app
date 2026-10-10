"""The session's loaded-skill set: written when a turn persists or a study closes."""

import json
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from agent_contract.skills import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import AgentSession, Project, Run, RunStatus
from pypsa_app.backend.referee.specs import settled_value
from pypsa_app.backend.services.agent.artifacts import read_artifact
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
            "specs.yaml must settle solved_network to the record path of a ready "
            "network in this project before the study can close"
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
        if part.get("type") != "tool-call" or "agent" in part:
            continue
        if part.get("name") != LOAD_TOOL_NAME:
            continue
        if _was_noop(part):
            continue
        args = part.get("args")
        if isinstance(args, dict) and args.get("skill") in SKILL_NAMES:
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


def close_study_for_run(db: Session, project: Project, run_id: UUID) -> None:
    """Close a completed bundle run's study once its session settled `solved_network`.

    The settled value must be a ready network in the project; the skill drop
    commits.
    """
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
    path = settled_value(read_artifact(session, "specs.yaml"), "solved_network")
    if not isinstance(path, str) or optional_network(project, path) is None:
        raise SolvedNetworkMissingError
    close_study(db, run)
    db.commit()
