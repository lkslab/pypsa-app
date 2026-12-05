"""Admin usage over all users."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_admin
from pypsa_app.backend.models import User, utcnow
from pypsa_app.backend.schemas.usage import AdminUsageResponse
from pypsa_app.backend.services.metering import views

router = APIRouter()


@router.get("/usage")
def get_usage(
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
    db: Annotated[Session, Depends(get_db)],
    month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
) -> AdminUsageResponse:
    """Instance spend for one UTC calendar month, the current one by default."""
    return views.admin_usage(db, views.parse_month(month, utcnow()))
