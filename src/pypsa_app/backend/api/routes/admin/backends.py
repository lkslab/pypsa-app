"""Admin compute-backend management."""

from collections.abc import Sequence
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
from pypsa_app.backend.services.runs.access import list_backends as list_all_backends

router = APIRouter()


@router.get("/backends", response_model=list[BackendResponse])
def list_backends(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.BACKENDS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> Sequence[ComputeBackendRow]:
    """List all registered compute backends."""
    return list_all_backends(db)


@router.get("/backends/{backend_id}", response_model=BackendResponse)
def get_backend_detail(
    backend: Annotated[
        ComputeBackendRow, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
) -> ComputeBackendRow:
    """Get a single backend by ID."""
    return backend


@router.put("/backends/{backend_id}/allowlist", response_model=BackendResponse)
def set_backend_allowlist(
    body: BackendAllowlistUpdate,
    backend: Annotated[
        ComputeBackendRow, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ComputeBackendRow:
    """Replace a backend's whole allowlist atomically."""
    return users_service.set_backend_allowlist(
        db, backend, user_ids=body.user_ids, actor=admin
    )
