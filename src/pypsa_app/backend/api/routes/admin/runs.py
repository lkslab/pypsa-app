"""Admin run management routes (bypasses owner/visibility rules)."""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_run, require_permission
from pypsa_app.backend.api.pagination import FilteredListParams
from pypsa_app.backend.api.utils.admin import apply_owner_and_visibility
from pypsa_app.backend.services.sync import delete_run_and_remote, list_runs_page
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.run import (
    RunAdminUpdate,
    RunListResponse,
    RunResponse,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/runs", response_model=RunListResponse)
def list_all_runs(
    filters: FilteredListParams = Depends(),
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(Permission.RUNS_MANAGE_ALL)),
) -> RunListResponse:
    """List ALL runs (admin only).

    Delegates to the shared list service, which already skips the visibility
    filter for RUNS_MANAGE_ALL holders.
    """
    return list_runs_page(db, admin, filters)


@router.patch("/runs/{run_id}", response_model=RunResponse)
def update_run_admin(
    run_id: UUID,
    body: RunAdminUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(Permission.RUNS_MANAGE_ALL)),
) -> RunResponse:
    """Update run properties (admin only) - can change owner, visibility"""
    run = load_run(db, run_id)
    if not run:
        raise HTTPException(404, "Run not found")

    changes = apply_owner_and_visibility(run, body, db)

    if changes:
        db.commit()
        db.refresh(run)
        logger.info(
            "Run updated by admin: %s - %s by %s",
            run.job_id,
            ", ".join(changes),
            admin.username,
        )

    return RunResponse.model_validate(run)


@router.delete("/runs/{run_id}", response_model=MessageResponse)
def delete_run_admin(
    run_id: UUID,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(Permission.RUNS_MANAGE_ALL)),
) -> MessageResponse:
    """Delete any run (admin only)"""
    run = load_run(db, run_id)
    if not run:
        raise HTTPException(404, "Run not found")

    message = delete_run_and_remote(run, db)
    logger.info("Run deleted by admin: %s by %s", run_id, admin.username)
    return MessageResponse(message=message)
