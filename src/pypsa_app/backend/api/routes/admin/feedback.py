"""Admin feedback listing: every rating and report, across every user."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.schemas.feedback import (
    FeedbackAdminResponse,
    FeedbackListResponse,
    FeedbackResponse,
)
from pypsa_app.backend.services.feedback import list_feedback_page

router = APIRouter()


class FeedbackFilterParams(FilteredListParams):
    """Pagination plus a lower time bound, one query-parameter model so
    FastAPI still explodes it into flat query params (it only does that for
    a lone Pydantic-model parameter, not one mixed with a bare sibling)."""

    after: datetime | None = None


@router.get("/feedback")
def list_feedback(
    filters: Annotated[FeedbackFilterParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],  # noqa: ARG001 auth dependency gates the route
) -> FeedbackListResponse:
    rows, meta = list_feedback_page(db, filters, after=filters.after)
    data = [
        FeedbackAdminResponse(
            **FeedbackResponse.model_validate(row).model_dump(),
            username=username,
            snapshot=row.snapshot,
        )
        for row, username in rows
    ]
    return FeedbackListResponse(data=data, meta=meta)
