"""Admin compute-backend management."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_backend,
    get_db,
    require_permission,
)
from pypsa_app.backend.models import ComputeBackendRow, Permission, User
from pypsa_app.backend.schemas.backend import BackendAllowlistUpdate, BackendResponse
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.runs import access

router = APIRouter()


@router.get("/backends")
def list_backends(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.BACKENDS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> list[BackendResponse]:
    """List all registered compute backends."""
    return access.admin_backends(db)


@router.get("/backends/{backend_id}")
def get_backend_detail(
    backend: Annotated[
        ComputeBackendRow, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
) -> BackendResponse:
    """Get a single backend by ID."""
    return access.backend_response(backend)


@router.put("/backends/{backend_id}/allowlist")
def set_backend_allowlist(
    body: BackendAllowlistUpdate,
    backend: Annotated[
        ComputeBackendRow, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> BackendResponse:
    """Replace a backend's whole allowlist atomically."""
    return users_service.set_backend_allowlist(
        db, backend, user_ids=body.user_ids, actor=admin
    )
