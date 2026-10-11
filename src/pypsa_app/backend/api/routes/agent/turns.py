"""The agent's push route: numbered turn events in, an ack out."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.api.deps import get_turn_log, require_turn_credential
from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE
from pypsa_app.backend.services.agent.turn_ingest import ingest_push
from pypsa_app.backend.services.agent.turn_log import TurnLog

router = APIRouter()


@router.post(
    "/turns/{message_id}/push",
    openapi_extra=SCOPED_CREDENTIAL_ROUTE,
    dependencies=[Depends(require_turn_credential)],
)
async def push_turn_events(
    message_id: uuid.UUID,
    batch: PushBatch,
    log: Annotated[TurnLog, Depends(get_turn_log)],
) -> PushAck:
    """Take a batch of a turn's events from its agent.

    Only the credential minted for this turn may call it.
    """
    return await ingest_push(log, message_id, batch)
