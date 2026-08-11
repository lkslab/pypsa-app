import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_db,
    require_network,
    require_permission,
)
from pypsa_app.backend.api.pagination import (
    FilteredListParams,
    PaginationParams,
)
from pypsa_app.backend.models import Network, Permission, User
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import (
    ComponentDataResponse,
    NetworkListResponse,
    NetworkResponse,
    NetworkUpdate,
)
from pypsa_app.backend.services.network import (
    NetworkService,
    delete_network_and_file,
    list_networks_page,
)

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/", response_model=NetworkListResponse)
def list_networks(
    filters: FilteredListParams = Depends(),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.NETWORKS_VIEW)),
) -> NetworkListResponse:
    """List networks with pagination and optional filtering."""
    return list_networks_page(db, user, filters)


@router.get("/{network_id}", response_model=NetworkResponse)
def get_network(
    auth: Authorized[Network] = Depends(require_network("read")),
) -> Network:
    """Get network by ID with owner info"""
    return auth.model


@router.patch("/{network_id}", response_model=NetworkResponse)
def update_network(
    body: NetworkUpdate,
    auth: Authorized[Network] = Depends(require_network("modify")),
    db: Session = Depends(get_db),
) -> Network:
    """Update network properties. Only owner or admin can update."""
    network = auth.model

    if body.visibility is not None:
        network.visibility = body.visibility
    if body.name is not None:
        network.name = body.name

    db.commit()
    db.refresh(network)

    logger.info(
        "Network updated",
        extra={
            "network_id": str(network.id),
            "updated_by": auth.user.username,
        },
    )

    return network


@router.get(
    "/{network_id}/components/{component_name}",
    response_model=ComponentDataResponse,
)
def get_component_data(
    component_name: str,
    auth: Authorized[Network] = Depends(require_network("read")),
    pagination: PaginationParams = Depends(),
    search: str | None = Query(None),
    name_eq: str | None = Query(None),
) -> ComponentDataResponse:
    service = NetworkService(auth.model.file_path)
    try:
        page = service.component_page(
            component_name,
            offset=pagination.offset,
            limit=pagination.limit,
            sort_by=pagination.sort_by,
            # None means "not asked for", the component table defaults to ascending.
            sort_dir=pagination.sort_dir or "asc",
            search=search,
            name_eq=name_eq,
        )
    except KeyError as exc:
        raise HTTPException(404, f"Component '{component_name}' not found") from exc

    return ComponentDataResponse(**page)


@router.delete("/{network_id}", response_model=MessageResponse)
def delete_network(
    auth: Authorized[Network] = Depends(require_network("modify")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Delete a network and its file."""
    message = delete_network_and_file(auth.model, db)
    return MessageResponse(message=message)
