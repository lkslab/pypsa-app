"""Admin run management routes (bypasses project-membership rules)."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_db,
    require_admin,
    require_run,
)
from pypsa_app.backend.models import Run, User
from pypsa_app.backend.schemas.common import FilteredListParams, MessageResponse
from pypsa_app.backend.schemas.run import RunListResponse
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.queries import list_all_runs_page

router = APIRouter()


@router.get("/runs")
def list_all_runs(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],
) -> RunListResponse:
    """List every run (admin only), regardless of project membership."""
    return list_all_runs_page(db, admin, filters)


@router.delete("/runs/{run_id}")
async def delete_run_admin(
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],
    auth: Annotated[Authorized[Run], Depends(require_run)],
) -> MessageResponse:
    """Delete any run (admin only), sending an active run's completion callback."""
    return await control.admin_delete_run(
        db, admin, auth.model, add_task=background_tasks.add_task
    )
