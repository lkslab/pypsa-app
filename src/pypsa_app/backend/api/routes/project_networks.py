"""A project's network listing."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.network import ProjectNetworkListResponse
from pypsa_app.backend.tasks.conversions import list_networks

router = APIRouter()


@router.get("/{project_id}/networks", openapi_extra=SCOPED_CREDENTIAL_ROUTE)
async def list_project_networks(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectNetworkListResponse:
    """List the project's networks, converting any new or changed network file."""
    return ProjectNetworkListResponse(data=await list_networks(db, auth.model))
