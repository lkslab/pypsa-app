"""Admin feedback listing: every rating and report, across every user."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.feedback import (
    FeedbackFilterParams,
    FeedbackListResponse,
)
from pypsa_app.backend.services.agent.feedback import list_feedback_page

router = APIRouter()


@router.get("/feedback")
def list_feedback(
    filters: Annotated[FeedbackFilterParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],  # noqa: ARG001 auth dependency gates the route
) -> FeedbackListResponse:
    return list_feedback_page(db, filters)
