"""Version information endpoints"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.version import VersionResponse
from pypsa_app.backend.services.version import version_response

router = APIRouter()


@router.get("/")
def get_version(
    db: Annotated[Session, Depends(get_db)],
) -> VersionResponse:
    """The single bootstrap payload the frontend branches on."""
    return version_response(db)
