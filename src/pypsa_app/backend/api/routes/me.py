"""The current user's wallet and usage."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db
from pypsa_app.backend.models import User, utcnow
from pypsa_app.backend.schemas.usage import MeUsageResponse, MeWalletResponse
from pypsa_app.backend.services.metering import views

router = APIRouter()


@router.get("/wallet")
def get_wallet(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> MeWalletResponse:
    """The user's balance and top-up, or only the currency when gating is off."""
    return views.me_wallet(db, user)


@router.get("/usage")
def get_usage(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
) -> MeUsageResponse:
    """The user's spend for one UTC calendar month, the current one by default."""
    return views.me_usage(db, user, views.parse_month(month, utcnow()))
