"""Admin network management routes (bypasses owner/visibility rules)."""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_network, require_permission
from pypsa_app.backend.api.utils.admin import apply_owner_and_visibility
from pypsa_app.backend.models import Network, Permission, User
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import (
    NetworkAdminUpdate,
    NetworkListResponse,
    NetworkResponse,
)
from pypsa_app.backend.services.network_queries import (
    delete_network_and_record,
    list_networks_page,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/networks")
def list_all_networks(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.NETWORKS_MANAGE_ALL))],
) -> NetworkListResponse:
    """List ALL networks (admin only).

    Delegates to the shared list service, which already skips the visibility
    filter for NETWORKS_MANAGE_ALL holders.
    """
    return list_networks_page(db, admin, filters)


@router.patch("/networks/{network_id}", response_model=NetworkResponse)
def update_network_admin(
    network_id: UUID,
    body: NetworkAdminUpdate,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.NETWORKS_MANAGE_ALL))],
) -> Network:
    """Update network properties (admin only) - can change owner, visibility, name"""
    network = load_network(db, network_id)
    if not network:
        raise HTTPException(404, "Network not found")

    changes = apply_owner_and_visibility(network, body, db)

    if body.name is not None:
        old_name = network.name or "(none)"
        network.name = body.name
        changes.append(f"name: {old_name} -> {body.name}")

    if changes:
        db.commit()
        db.refresh(network)
        logger.info(
            "Network updated by admin: %s - %s by %s",
            network.filename,
            ", ".join(changes),
            admin.username,
        )

    return network


@router.delete("/networks/{network_id}")
def delete_network_admin(
    network_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.NETWORKS_MANAGE_ALL))],
) -> MessageResponse:
    """Delete any network (admin only)"""
    network = load_network(db, network_id)
    if not network:
        raise HTTPException(404, "Network not found")

    message = delete_network_and_record(network, db)
    logger.info("Network deleted by admin: %s by %s", network.filename, admin.username)
    return MessageResponse(message=message)
