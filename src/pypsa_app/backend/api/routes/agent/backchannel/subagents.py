"""A parent turn's dispatch call, relayed to spawn a child session and turn."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import get_db, get_turn_registry
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    require_editor,
)
from pypsa_app.backend.schemas.agent import (
    SubagentDispatchRequest,
    SubagentDispatchResponse,
)
from pypsa_app.backend.services.agent.subagents import (
    dispatch_subagent,
    settle_dispatch_failure,
)
from pypsa_app.backend.services.agent.turns import TurnRegistry

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/subagents", status_code=201)
async def create_subagent_dispatch(
    body: SubagentDispatchRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
    turns: Annotated[TurnRegistry, Depends(get_turn_registry)],
) -> SubagentDispatchResponse:
    """Spawn ``body.name``'s child session off the calling turn and start its
    own turn in the background.

    Dispatch spends budget and grants may write, matching the runs back
    channel's own EDITOR requirement.
    """
    user = context.user
    turn = context.turn
    project = context.project

    dispatched = await run_in_threadpool(
        dispatch_subagent,
        db,
        turn=turn,
        user=user,
        project=project,
        name=body.name,
        input_data=body.input,
        call_id=body.call_id,
    )
    try:
        turns.start(dispatched.spec)
    except Exception:
        logger.warning(
            "Subagent turn start failed, settling child message to interrupted",
            extra={
                "session_id": str(dispatched.child_session_id),
                "message_id": str(dispatched.child_message_id),
            },
            exc_info=True,
        )
        await run_in_threadpool(
            settle_dispatch_failure, db, dispatched.child_message_id
        )
        raise
    logger.info(
        "Subagent dispatched",
        extra={
            "session_id": str(dispatched.child_session_id),
            "subagent_name": body.name,
        },
    )
    return SubagentDispatchResponse(
        monitor_id=dispatched.monitor_id,
        session_id=dispatched.child_session_id,
        name=body.name,
        status="dispatched",
    )
