"""Version information endpoints"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.version import VersionResponse
from pypsa_app.backend.services.version import version_response

router = APIRouter()


@router.get("/")
def get_version(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> VersionResponse:
    """The single bootstrap payload the frontend branches on."""
    return version_response(db, user)
