"""Admin run management routes (bypasses project-membership rules)."""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    audit_admin_override,
    get_backend_registry,
    get_db,
    load_run,
    require_permission,
)
from pypsa_app.backend.models import Permission, ProjectRole, User
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.policy import effective_role, satisfies
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.run import RunListResponse
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.queries import list_all_runs_page
from pypsa_app.backend.settings import settings

router = APIRouter()
logger = logging.getLogger(__name__)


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
    run = load_run(db, run_id)
    if not run:
        raise HTTPException(404, "Run not found")

    access = effective_role(
        admin,
        run.project,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )
    # via_admin always resolves to OWNER, so it must be audited explicitly or
    # satisfies would silently wave it through.
    if access.via_admin or not satisfies(access, ProjectRole.EDITOR):
        audit_admin_override(admin, run.project, action="delete run")

    control.delete_run(db, run, registry)
    logger.info("Run deleted by admin: %s by %s", run_id, admin.username)
    return MessageResponse(message="Run removed")
