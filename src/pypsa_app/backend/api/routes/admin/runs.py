"""Admin run management routes (bypasses project-membership rules)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_backend_registry,
    get_db,
    get_run_or_404,
    require_permission,
)
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.common import FilteredListParams, MessageResponse
from pypsa_app.backend.schemas.run import RunListResponse
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.queries import list_all_runs_page

router = APIRouter()


@router.get("/runs")
def list_all_runs(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],
) -> RunListResponse:
    """List every run (admin only), regardless of project membership."""
    return list_all_runs_page(db, admin, filters)


@router.delete("/runs/{run_id}")
def delete_run_admin(
    run_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> MessageResponse:
    """Delete any run (admin only)"""
    return control.admin_delete_run(db, admin, get_run_or_404(db, run_id), registry)
