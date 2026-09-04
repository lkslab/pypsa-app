"""Network routes.

`local_router` carries the one route that only makes sense on the user's own
machine, adopting a network file by path instead of uploading a copy of it.
Server mode never mounts it.
"""

import logging
import re
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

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
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import (
    ComponentDataResponse,
    MapGeoResponse,
    NetworkListResponse,
    NetworkRegisterRequest,
    NetworkResponse,
    NetworkUpdate,
)
from pypsa_app.backend.services.map_geo import UnknownBusCarrierError, network_map
from pypsa_app.backend.services.network_import import (
    NetworkRegistrationError,
    register_network_path,
)
from pypsa_app.backend.services.network_load import load_network
from pypsa_app.backend.services.network_queries import (
    delete_network_and_record,
    list_networks_page,
)
from pypsa_app.backend.services.record import component_page
from pypsa_app.backend.utils.validation import InvalidPathError

# Anything outside printable ASCII (so headers, which starlette encodes as
# latin-1, never choke on it), plus quotes and slashes that would break out
# of the quoted filename or a path segment.
_UNSAFE_FILENAME_CHARS = re.compile(r'[^\x20-\x7e]|["\\/]')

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
    """Adopt a network file on this machine, reading it where it lies.

    Registering a path already known re-reads the file onto its existing row, so
    the same call both adds a network and picks up an edit to one.
    """
    try:
        return register_network_path(db, Path(body.path), user)
    except NetworkRegistrationError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    except InvalidPathError as exc:
        # The file vanished between the check and the read.
        raise HTTPException(exc.status_code, exc.detail) from exc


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
    """One page of a component's static table, read straight from the record.

    No network is built for this. The record answers the page out of parquet.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    try:
        page = component_page(
            Path(auth.model.record_path),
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


@router.get("/{network_id}/map")
def get_network_map(
    auth: Annotated[Authorized[Network], Depends(require_network("read"))],
    carrier: Annotated[str | None, Query()] = None,
) -> MapGeoResponse:
    """One bus carrier's locations and branches, read straight from the record.

    No network is built for this either, and nothing here is cached server-side.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    try:
        payload = network_map(Path(auth.model.record_path), carrier)
    except UnknownBusCarrierError as exc:
        raise HTTPException(404, str(exc)) from exc
    return MapGeoResponse(**payload)


def _export_filename(name: str | None) -> str:
    """A network's name, made ASCII- and header-safe, plus ``.nc``.

    Falls back to ``network`` when the name is absent, entirely non-ASCII, or
    nothing else survives the strip, so the header is never empty, malformed,
    or unencodable (starlette writes headers as latin-1).
    """
    cleaned = _UNSAFE_FILENAME_CHARS.sub("", name or "").strip()
    return f"{cleaned or 'network'}.nc"


@router.get("/{network_id}/export", dependencies=[Depends(rate_limit_expensive)])
def export_network(
    auth: Annotated[Authorized[Network], Depends(require_network("read"))],
) -> FileResponse:
    """Build the network on demand and hand it back as netCDF.

    Generated fresh into a temp file per request and unlinked once the
    response has streamed. The LRU behind `load_network` caches the built
    `pypsa.Network`, never these bytes, so nothing netcdf is stored.
    """
    network = auth.model
    if network.record_missing:
        raise HTTPException(404, "Network record not found")

    n = load_network(Path(network.record_path))

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".nc", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        n.export_to_netcdf(tmp_path)

        filename = _export_filename(network.name)
        return FileResponse(
            tmp_path,
            media_type="application/x-netcdf",
            background=BackgroundTask(tmp_path.unlink, missing_ok=True),
            # Built by hand rather than through FileResponse's `filename=`,
            # which switches to the RFC 5987 `filename*=` form for names with
            # spaces instead of the plain quoted form.
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        # Once the BackgroundTask above is registered, it owns the cleanup.
        # Anything that raises before that point (export, header encoding)
        # would otherwise leak the file this function already wrote.
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


@router.delete("/{network_id}")
def delete_network(
    auth: Annotated[Authorized[Network], Depends(require_network("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a network and its record."""
    message = delete_network_and_record(auth.model, db)
    return MessageResponse(message=message)
