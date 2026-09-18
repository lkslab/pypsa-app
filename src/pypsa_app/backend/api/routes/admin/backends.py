"""Admin Snakedispatch-backend management."""

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_backend, get_db, require_permission
from pypsa_app.backend.models import Permission, SnakedispatchBackend, User
from pypsa_app.backend.schemas.backend import BackendResponse

router = APIRouter()


@router.get("/backends", response_model=list[BackendResponse])
def list_backends(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.BACKENDS_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> Sequence[SnakedispatchBackend]:
    """List all registered Snakedispatch backends."""
    return db.scalars(
        select(SnakedispatchBackend).order_by(SnakedispatchBackend.name)
    ).all()


@router.get("/backends/{backend_id}", response_model=BackendResponse)
def get_backend_detail(
    backend: Annotated[
        SnakedispatchBackend, Depends(get_backend(Permission.BACKENDS_MANAGE))
    ],
) -> SnakedispatchBackend:
    """Get a single backend by ID."""
    return backend
