"""Admin meta endpoints (permission catalogue)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.auth import PermissionsResponse
from pypsa_app.backend.services.accounts import users as users_service

router = APIRouter()


@router.get("/permissions")
def get_permissions(
    admin: Annotated[User, Depends(require_permission(Permission.USERS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> PermissionsResponse:
    """Get all available permissions and role mappings"""
    return users_service.permissions_catalogue()
