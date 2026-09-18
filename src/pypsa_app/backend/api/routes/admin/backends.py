"""Admin Snakedispatch-backend management."""

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_backend,
    get_db,
    require_permission,
)
from pypsa_app.backend.models import Permission, SnakedispatchBackend, User
from pypsa_app.backend.schemas.backend import BackendAllowlistUpdate, BackendResponse
from pypsa_app.backend.services import users as users_service

router = APIRouter()


@router.get("/backends", response_model=list[BackendResponse])
def list_backends(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.BACKENDS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> Sequence[SnakedispatchBackend]:
    """List all registered Snakedispatch backends."""
    return db.scalars(
        select(SnakedispatchBackend)
        .options(selectinload(SnakedispatchBackend.allowlist_users))
        .order_by(SnakedispatchBackend.name)
    ).all()


@router.get("/backends/{backend_id}", response_model=BackendResponse)
def get_backend_detail(
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
) -> SnakedispatchBackend:
    """Get a single backend by ID."""
    return backend


@router.put("/backends/{backend_id}/allowlist", response_model=BackendResponse)
def set_backend_allowlist(
    body: BackendAllowlistUpdate,
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
    admin: Annotated[User, Depends(get_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> SnakedispatchBackend:
    """Replace a backend's whole allowlist atomically."""
    return users_service.set_backend_allowlist(
        db, backend, user_ids=body.user_ids, actor=admin
    )
