"""Admin network management routes (bypasses project-membership rules)."""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    audit_admin_override,
    get_db,
    load_network,
    require_permission,
)
from pypsa_app.backend.models import Permission, ProjectRole, User
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.policy import effective_role, satisfies
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import NetworkListResponse
from pypsa_app.backend.services.network_queries import (
    delete_network_and_record,
    list_all_networks_page,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/networks")
def list_all_networks(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],
) -> NetworkListResponse:
    """List every network (admin only), regardless of project membership."""
    return list_all_networks_page(db, admin, filters)


@router.delete("/networks/{network_id}")
def delete_network_admin(
    network_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],
) -> MessageResponse:
    """Delete any network (admin only)"""
    network = load_network(db, network_id)
    if not network:
        raise HTTPException(404, "Network not found")

    access = effective_role(admin, network.project)
    # Audited whenever PROJECTS_MANAGE_ALL did some or all of the work: either
    # no membership row at all (via_admin, effective_role's own bypass always
    # resolves that to OWNER, which trivially satisfies every minimum), or an
    # explicit row that ranks below what this action would ordinarily need.
    if access.via_admin or not satisfies(access, ProjectRole.EDITOR):
        audit_admin_override(admin, network.project, action="delete network")

    message = delete_network_and_record(network, db)
    logger.info("Network deleted by admin: %s by %s", network.filename, admin.username)
    return MessageResponse(message=message)
