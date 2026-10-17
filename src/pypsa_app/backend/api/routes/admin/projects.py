"""Admin project listing (bypasses project-membership rules).

Read-only: an admin acts on a project through the ordinary project routes,
each audited by ``require_project`` there. No delete route here.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.schemas.project import AdminProjectListResponse
from pypsa_app.backend.services.projects.project import list_all_projects_page

router = APIRouter()


@router.get("/projects")
def list_all_projects(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],  # noqa: ARG001 auth dependency gates the route
) -> AdminProjectListResponse:
    """List every project (admin only), regardless of membership.

    Each row carries its owners, member count and the four content counts
    (networks, runs, reports, sessions), and reports ``instance_visible`` raw
    rather than masked by whether the setting is currently enabled.
    """
    return list_all_projects_page(db, filters)
