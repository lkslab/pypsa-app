"""Network routes.

`local_router` carries the one route that only makes sense on the user's own
machine: adopting a `.nc` file where it lies instead of uploading a copy of it.
Server mode never mounts it.
"""

import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    UNSET,
    Authorized,
    get_db,
    require_network,
    require_permission,
    resolve_project_assignment,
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
    NetworkRegisterRequest,
    NetworkResponse,
    NetworkUpdate,
)
from pypsa_app.backend.services.network import (
    NetworkRegistrationError,
    NetworkService,
    delete_network_and_file,
    list_networks_page,
    register_network_path,
)
from pypsa_app.backend.utils.validation import InvalidPathError

router = APIRouter()
local_router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/")
def list_networks(
    filters: Annotated[FilteredListParams, Depends()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_VIEW))],
) -> NetworkListResponse:
    """List networks with pagination and optional filtering."""
    return list_networks_page(db, user, filters)


@local_router.post("/register", response_model=NetworkResponse, status_code=201)
def register_network(
    body: NetworkRegisterRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_MODIFY))],
) -> Network:
    """Adopt a local `.nc` file as a network, referencing it where it lies.

    Registering a path already known re-reads the file onto its existing row, so
    the same call both adds a network and picks up an edit to one.
    """
    try:
        result = register_network_path(db, Path(body.path), user)
    except NetworkRegistrationError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    except InvalidPathError as exc:
        # The file vanished between the check and the read.
        raise HTTPException(exc.status_code, exc.detail) from exc
    return result.network


@router.get("/{network_id}", response_model=NetworkResponse)
def get_network(
    auth: Annotated[Authorized[Network], Depends(require_network("read"))],
) -> Network:
    """Get network by ID with owner info"""
    return auth.model


@router.patch("/{network_id}", response_model=NetworkResponse)
def update_network(
    body: NetworkUpdate,
    auth: Annotated[Authorized[Network], Depends(require_network("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> Network:
    """Update network properties. Only owner or admin can update."""
    network = auth.model

    if body.visibility is not None:
        network.visibility = body.visibility
    if body.name is not None:
        network.name = body.name

    project = resolve_project_assignment(db, auth.user, network.user_id, body)
    if project is not UNSET:
        network.project_id = project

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
)
def get_component_data(
    component_name: str,
    auth: Annotated[Authorized[Network], Depends(require_network("read"))],
    pagination: Annotated[PaginationParams, Depends()],
    search: Annotated[str | None, Query()] = None,
    name_eq: Annotated[str | None, Query()] = None,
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


@router.delete("/{network_id}")
def delete_network(
    auth: Annotated[Authorized[Network], Depends(require_network("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a network and its file."""
    message = delete_network_and_file(auth.model, db)
    return MessageResponse(message=message)
