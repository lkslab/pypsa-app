"""Admin meta endpoints (permission catalogue)."""

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.permissions import get_role_permissions
from pypsa_app.backend.schemas.auth import PermissionsResponse

router = APIRouter()


@router.get("/permissions", response_model=PermissionsResponse)
def get_permissions(
    admin: User = Depends(require_permission(Permission.USERS_MANAGE)),
) -> PermissionsResponse:
    """Get all available permissions and role mappings"""
    return PermissionsResponse(
        permissions=[p.value for p in Permission],
        role_permissions={
            role.value: [p.value for p in perms]
            for role, perms in get_role_permissions().items()
        },
    )
