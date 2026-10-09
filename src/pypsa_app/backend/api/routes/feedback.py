"""User-facing feedback routes: rate/clear a message's thumb, submit a report.

Server mode only, mounted alongside ``auth.router`` in ``main.py``. Every call
takes the user from the session. The request bodies never carry one.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.feedback import (
    FeedbackCreate,
    FeedbackResponse,
    RatingRequest,
)
from pypsa_app.backend.services.agent.feedback import (
    clear_rating,
    rate_message,
    submit_feedback,
)

router = APIRouter()


@router.put("/agent/sessions/{session_id}/messages/{message_id}/feedback")
def rate(
    session_id: UUID,
    message_id: UUID,
    body: RatingRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> FeedbackResponse:
    row = rate_message(db, user, session_id, message_id, body)
    return FeedbackResponse.model_validate(row)


@router.delete(
    "/agent/sessions/{session_id}/messages/{message_id}/feedback", status_code=204
)
def clear(
    session_id: UUID,
    message_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> None:
    clear_rating(db, user, session_id, message_id)


@router.post("/feedback", status_code=201)
def submit(
    body: FeedbackCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> FeedbackResponse:
    row = submit_feedback(db, user, body)
    return FeedbackResponse.model_validate(row)
