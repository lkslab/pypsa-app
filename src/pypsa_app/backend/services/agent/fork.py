"""Branch a session at an earlier message into a new session on a copied project."""

from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentRun,
    AgentSession,
    BoardEntry,
    MessageStatus,
    ProjectRole,
    Study,
)
from pypsa_app.backend.schemas.agent_fork import AgentSessionForkResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.agent.session_view import session_view
from pypsa_app.backend.services.agent.turn_open import (
    copy_thread_message,
    open_fork_reply_turn,
)
from pypsa_app.backend.services.agent.versions import PROMPT_ROLES
from pypsa_app.backend.services.projects.fork import (
    IdMap,
    copy_project,
    copy_project_files,
)
from pypsa_app.backend.services.projects.project import owner_project_response
from pypsa_app.backend.workdir.paths import create_session_dir, project_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.agent.session_log import SessionLog


@dataclass
class ForkResult:
    session: AgentSession
    project: Project
    message_id: uuid.UUID | None


async def fork_response(
    log: SessionLog, db: Session, user: User, result: ForkResult
) -> AgentSessionForkResponse:
    """The branch in full, its project, and the queued reply if any."""
    return AgentSessionForkResponse(
        session=await session_view(log, db, user, result.session),
        project=owner_project_response(result.project, user),
        message_id=result.message_id,
    )


def _find_target(session: AgentSession, message_id: uuid.UUID) -> AgentMessage:
    target = next((m for m in session.messages if m.id == message_id), None)
    if target is None:
        msg = "Message not found"
        raise NotFoundError(msg)
    if target.role == "event":
        msg = "A fork needs a user message or a completed assistant message"
        raise UnprocessableError(msg)
    if target.role == "assistant" and target.status != MessageStatus.COMPLETE:
        msg = "Only a completed assistant message can be forked at"
        raise UnprocessableError(msg)
    return target


def _thread_to(session: AgentSession, target: AgentMessage) -> list[AgentMessage]:
    """The rows the branch keeps: each earlier prompt with its active reply, then
    the target (an assistant target's prompt first)."""
    replies = {m.prompt_id: m for m in session.messages if m.active and m.prompt_id}
    prompt_id = target.prompt_id if target.role == "assistant" else target.id
    kept: list[AgentMessage] = []
    for message in session.messages:
        if message.role not in PROMPT_ROLES or message.prompt_id is not None:
            continue
        kept.append(message)
        if message.id == prompt_id:
            break
        if message.id in replies:
            kept.append(replies[message.id])
    if target.role == "assistant":
        kept.append(target)
    return kept


def fork_session(
    db: Session,
    access: Access,
    user: User,
    session: AgentSession,
    message_id: uuid.UUID,
) -> ForkResult:
    """Copy the project and the thread up to ``message_id`` into a new session.

    A user message leaves a prompt nothing answers, so that fork queues the reply
    turn. Commits once. A failure rolls back and removes the partial directory.
    """
    require(access, ProjectRole.VIEWER)
    target = _find_target(session, message_id)
    if any(m.status in OPEN_STATUSES for m in session.messages):
        msg = "A turn is already running in this session"
        raise ConflictError(msg)
    kept = _thread_to(session, target)

    new_session_id = uuid.uuid4()
    id_map = IdMap()
    id_map.add(session.id, new_session_id)
    new_ids = {m.id: uuid.uuid4() for m in kept}
    for old, new in new_ids.items():
        id_map.add(old, new)

    holder: list[Project] = []

    def copy_rows() -> tuple[AgentSession, uuid.UUID]:
        project, _ = copy_project(db, session.project, user, id_map=id_map)
        holder.append(project)
        branch = AgentSession(
            id=new_session_id,
            user_id=user.id,
            project_id=project.id,
            parent_session_id=session.id,
            parent_message_id=target.id,
            name=session.name,
            title_source=session.title_source,
            model=session.model,
            skills=list(session.skills),
        )
        db.add(branch)
        db.flush()
        for old in kept:
            db.add(
                copy_thread_message(
                    old,
                    message_id=new_ids[old.id],
                    session_id=new_session_id,
                    prompt_id=new_ids[old.prompt_id] if old.prompt_id else None,
                    remap=id_map.remap,
                )
            )
            db.flush()
        _link_board_entries(db, session, id_map)
        _copy_runs(db, session, new_ids, new_session_id, id_map)
        _copy_studies(db, session, project, new_session_id, id_map)
        db.flush()
        copy_project_files(
            session.project, project, session_ids={session.id: new_session_id}
        )
        create_session_dir(project, new_session_id)
        return branch, new_ids[kept[-1].id]

    reply_id: uuid.UUID | None = None
    try:
        if target.role == "user":
            branch, reply_id = open_fork_reply_turn(db, copy_rows)
        else:
            branch, _ = copy_rows()
        db.commit()
    except BaseException:
        dest = project_dir(holder[0]) if holder else None
        db.rollback()
        if dest is not None:
            shutil.rmtree(dest, ignore_errors=True)
        raise
    return ForkResult(session=branch, project=holder[0], message_id=reply_id)


def _link_board_entries(db: Session, session: AgentSession, id_map: IdMap) -> None:
    """Point the copied board entries at the copied messages, once those exist."""
    old_entries = db.scalars(
        select(BoardEntry).where(
            BoardEntry.project_id == session.project_id,
            BoardEntry.message_id.is_not(None),
        )
    )
    for old in old_entries:
        if old.message_id is None:
            continue
        new_message = id_map.get(old.message_id)
        if not new_message:
            continue
        copy = db.get(BoardEntry, uuid.UUID(str(id_map.get(old.id))))
        if copy is not None:
            copy.message_id = uuid.UUID(new_message)


def _copy_runs(
    db: Session,
    session: AgentSession,
    new_ids: dict[uuid.UUID, uuid.UUID],
    new_session_id: uuid.UUID,
    id_map: IdMap,
) -> None:
    runs = db.scalars(
        select(AgentRun).where(
            AgentRun.session_id == session.id, AgentRun.message_id.in_(new_ids)
        )
    ).all()
    for run in runs:
        db.add(
            AgentRun(
                session_id=new_session_id,
                message_id=new_ids[run.message_id],
                agent=run.agent,
                parent_call_id=run.parent_call_id,
                call_id=run.call_id,
                input=id_map.remap(run.input),
                output=id_map.remap(run.output),
                status=run.status,
                error=run.error,
                requests=run.requests,
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                cache_read_tokens=run.cache_read_tokens,
                cache_write_tokens=run.cache_write_tokens,
                started_at=run.started_at,
                finished_at=run.finished_at,
            )
        )


def _copy_studies(
    db: Session,
    session: AgentSession,
    project: Project,
    new_session_id: uuid.UUID,
    id_map: IdMap,
) -> None:
    studies = db.scalars(select(Study).where(Study.session_id == session.id)).all()
    for study in studies:
        db.add(
            Study(
                project_id=project.id,
                session_id=new_session_id,
                specs=id_map.remap(study.specs),
                bundle=id_map.remap(study.bundle),
                review=id_map.remap(study.review),
                review_bundle_hash=study.review_bundle_hash,
                created_at=study.created_at,
                updated_at=study.updated_at,
                closed_at=study.closed_at,
                result_run_id=study.result_run_id,
            )
        )
