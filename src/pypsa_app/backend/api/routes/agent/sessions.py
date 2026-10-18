"""Assistant chat sessions. Private to their creator, everyone else including
admins gets 404 on the ordinary routes. A project's other members and
editors reach a session's project-scoped side effects through the back
channel instead, gated by role rather than ownership."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from agent_contract.schemas import ToolSpec
from pypsa_app.backend.api.deps import (
    get_active_user,
    get_db,
    get_turn_log,
    require_editable_session,
    resolve_body_project,
)
from pypsa_app.backend.models import (
    AgentSession,
    ProjectRole,
    User,
)
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import (
    ActiveVersionRequest,
    AgentArtifactCheckResponse,
    AgentCancelResponse,
    AgentMessageCreate,
    AgentMessageResponse,
    AgentSessionCreate,
    AgentSessionResponse,
    AgentSessionUpdate,
    KnowledgeDocument,
    SubagentSummary,
    ToolCallDetail,
    TurnStartedResponse,
)
from pypsa_app.backend.schemas.artifacts import ArtifactContent
from pypsa_app.backend.services.agent.artifacts import peek_artifact
from pypsa_app.backend.services.agent.knowledge_docs import (
    PolicyFilters,
    session_document,
    session_subagents,
    session_tools,
)
from pypsa_app.backend.services.agent.session import (
    create_session as create_session_row,
)
from pypsa_app.backend.services.agent.session import (
    delete_agent_session,
    get_own_session,
    get_session_message,
    list_own_sessions,
    request_cancel,
)
from pypsa_app.backend.services.agent.session import (
    update_session as update_session_row,
)
from pypsa_app.backend.services.agent.session_report import bound_report_id
from pypsa_app.backend.services.agent.session_view import (
    artifact_check,
    message_responses,
    session_response,
    session_responses,
    tool_call_detail,
)
from pypsa_app.backend.services.agent.stage import session_stage
from pypsa_app.backend.services.agent.turn_log import TurnLog
from pypsa_app.backend.services.agent.turn_open import (
    start_interactive_turn,
    start_regenerate_turn,
)
from pypsa_app.backend.services.agent.turn_stream import turn_sse
from pypsa_app.backend.services.agent.versions import (
    set_active_version,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/sessions/")
def list_sessions(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filter_q: Annotated[str | None, Query(description="JSON filter AST")] = None,
) -> list[AgentSessionResponse]:
    return session_responses(db, list_own_sessions(db, user, filter_q))


@router.get("/sessions/{session_id}")
def get_session(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    session = get_own_session(db, user, session_id)
    return session_response(db, session)


@router.post("/sessions/", status_code=201)
def create_session(
    body: AgentSessionCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    """Create a session in ``body.project_id``, which requires EDITOR there.

    A viewer of it gets 403, a stranger's project id gets 404, both before
    ``body.report_id`` is looked at, so a viewer never learns whether a
    report id is valid.

    A set ``report_id`` is validated against the resolved project and bound
    to the new session. A report from another project or an unknown id both
    get the same 404.
    """
    project = resolve_body_project(
        db, user, body.project_id, ProjectRole.EDITOR, request=request
    )
    report_id = (
        bound_report_id(db, project, body.report_id)
        if body.report_id is not None
        else None
    )
    session = create_session_row(db, user, project, body, report_id)
    return session_response(db, session)


@router.patch("/sessions/{session_id}")
def update_session(
    session_id: uuid.UUID,
    body: AgentSessionUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentSessionResponse:
    session = get_own_session(db, user, session_id)
    session = update_session_row(db, session, body)
    return session_response(db, session)


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> None:
    delete_agent_session(get_own_session(db, user, session_id), db)


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[AgentMessageResponse]:
    """The session's messages, each carrying the caller's own rating if any.

    In local mode ``ratings_for_session`` returns an empty dict (no
    ``Feedback`` row can exist there), so no mode branch is needed.
    """
    return message_responses(db, user, get_own_session(db, user, session_id))


@router.get("/sessions/{session_id}/calls/{call_id}")
def get_tool_call(
    session_id: uuid.UUID,
    call_id: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ToolCallDetail:
    """One stored tool call with its arguments and the whole return the model read.

    The message list carries a call's preview only; the Context tab reads
    this when a reader expands the call, a dispatch's full brief included.
    Nested agents' calls are stored the same way, so theirs resolve too.
    """
    return tool_call_detail(get_own_session(db, user, session_id), call_id)


@router.get("/sessions/{session_id}/artifacts/check")
def check_session_artifacts(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    stage: Stage = "scoping",
) -> AgentArtifactCheckResponse:
    """Run the specs check at stage, owner only.

    Registered ahead of ``/artifacts/{name}`` so check is never swallowed as
    an artifact name.
    """
    return artifact_check(db, get_own_session(db, user, session_id), stage)


@router.get("/sessions/{session_id}/artifacts/{name}")
def get_session_artifact(
    session_id: uuid.UUID,
    name: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ArtifactContent:
    """Peek a session artifact, owner only, never scaffolding it.

    Unlike the model's own back-channel read, an observer leaves no trace.
    A fresh specs.yaml stays unwritten.
    """
    return peek_artifact(get_own_session(db, user, session_id), name)


@router.get("/sessions/{session_id}/knowledge/{path:path}")
async def get_session_knowledge_document(
    session_id: uuid.UUID,
    path: str,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filters: Annotated[PolicyFilters, Query()],
) -> KnowledgeDocument:
    """What the session read beyond its files, for the owner.

    `instructions` is the prompt text, `tools/…` a tool definition,
    `policy/…` a registry answer, the rest a knowledge base card, each
    addressed as its Context tab row is. Never fetches the knowledge base, so
    a reader leaves no trace.
    """
    session = get_own_session(db, user, session_id)
    return await session_document(
        db, session, path, filters, stage=session_stage(db, session)
    )


@router.get("/sessions/{session_id}/tools")
async def list_session_tools(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[ToolSpec]:
    """The tool definitions a turn of this session hands the model, at its stage."""
    session = get_own_session(db, user, session_id)
    return await session_tools(db, session, session_stage(db, session))


@router.get("/sessions/{session_id}/subagents")
async def list_session_subagents(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[SubagentSummary]:
    """The subagents a turn of this session can dispatch, with their tools."""
    session = get_own_session(db, user, session_id)
    return await session_subagents(db, session)


@router.post("/sessions/{session_id}/messages")
async def post_message(
    body: AgentMessageCreate,
    db: Annotated[Session, Depends(get_db)],
    session: Annotated[AgentSession, Depends(require_editable_session)],
    log: Annotated[TurnLog, Depends(get_turn_log)],
) -> TurnStartedResponse:
    """Async on purpose. start_turn needs the running event loop, and a sync
    route would execute in a threadpool thread without one. Every DB touch
    behind the refusals and the new message pair happens in
    `open_interactive_turn`, off the loop.

    Starting a turn demands EDITOR on the session's project, not just
    ownership. A caller demoted to viewer since the session was created still
    owns the session but gets 403 here."""
    return await start_interactive_turn(
        log, db, session, body.content, skill=body.skill
    )


@router.post("/sessions/{session_id}/messages/{message_id}/regenerate")
async def regenerate_message(
    session_id: uuid.UUID,  # noqa: ARG001 path param the session dependency resolves
    message_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    session: Annotated[AgentSession, Depends(require_editable_session)],
    log: Annotated[TurnLog, Depends(get_turn_log)],
) -> TurnStartedResponse:
    """Answer the session's last prompt again as a new version of its last
    reply. Async for the same reason as `post_message`."""
    return await start_regenerate_turn(log, db, session, message_id)


@router.put(
    "/sessions/{session_id}/messages/{message_id}/active-version", status_code=204
)
def put_active_version(
    session_id: uuid.UUID,  # noqa: ARG001 path param the session dependency resolves
    message_id: uuid.UUID,
    body: ActiveVersionRequest,
    db: Annotated[Session, Depends(get_db)],
    session: Annotated[AgentSession, Depends(require_editable_session)],
) -> Response:
    """Switch the last reply to its ``body.index``-th completed version."""
    set_active_version(db, session, message_id, body.index)
    return Response(status_code=204)


def _last_event_id(raw: str | None) -> int | None:
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


@router.get("/sessions/{session_id}/events")
def stream_events(
    session_id: uuid.UUID,
    message: Annotated[uuid.UUID, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    log: Annotated[TurnLog, Depends(get_turn_log)],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """SSE for one turn, served from the turn log by any replica.

    A fresh join opens with a snapshot of the parts folded so far, then the
    tail. A reconnect sends ``Last-Event-ID`` and gets only later events.
    """
    get_session_message(db, get_own_session(db, user, session_id), message)
    return StreamingResponse(
        turn_sse(log, message, _last_event_id(last_event_id)),
        media_type="text/event-stream",
    )


@router.post("/sessions/{session_id}/cancel")
def cancel(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> AgentCancelResponse:
    """Flag the session's streaming turn, the agent stops on its next ack."""
    return request_cancel(db, get_own_session(db, user, session_id))
