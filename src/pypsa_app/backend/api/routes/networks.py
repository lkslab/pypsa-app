"""Network routes.

`local_router` carries the one route that only makes sense on the user's own
machine, adopting a network file by path instead of uploading a copy of it.
Server mode never mounts it.
"""

import logging
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    require_network,
    resolve_owner_project,
)
from pypsa_app.backend.models import Network, ProjectRole, User
from pypsa_app.backend.pagination import (
    FilteredListParams,
    PaginationParams,
)
from pypsa_app.backend.policy import effective_role
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import (
    ComponentDataResponse,
    MapFramesResponse,
    MapGeoResponse,
    MapMetricsResponse,
    MapSnapshotsResponse,
    MapSourcesResponse,
    NetworkListResponse,
    NetworkRegisterRequest,
    NetworkResponse,
    NetworkUpdate,
    SourceValuesResponse,
)
from pypsa_app.backend.services.map.catalog import (
    network_map_sources,
    network_source_values,
)
from pypsa_app.backend.services.networks.load import load_network
from pypsa_app.backend.services.networks.queries import (
    delete_network_and_record,
    list_networks_page,
    network_response,
)
from pypsa_app.backend.services.networks.registration import register_network_path
from pypsa_app.backend.services.record import component_page
from pypsa_app.backend.services.statistics.frames import network_map_frames
from pypsa_app.backend.services.statistics.geo import network_map
from pypsa_app.backend.services.statistics.metrics import network_map_metrics
from pypsa_app.backend.services.statistics.time import Step, network_map_snapshots
from pypsa_app.backend.settings import settings

# Anything outside printable ASCII (so headers, which starlette encodes as
# latin-1, never choke on it), plus quotes and slashes that would break out
# of the quoted filename or a path segment.
_UNSAFE_FILENAME_CHARS = re.compile(r'[^\x20-\x7e]|["\\/]')

router = APIRouter()
local_router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/")
def list_networks(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> NetworkListResponse:
    """List networks with pagination and optional filtering."""
    return list_networks_page(db, user, filters)


@local_router.post("/register", status_code=201)
def register_network(
    body: NetworkRegisterRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> NetworkResponse:
    """Adopt a network file on this machine, reading it where it lies.

    Registering a path already known re-reads the file onto its existing row,
    so the same call both adds a network and picks up an edit to one. Lands in
    the caller's personal project unless ``project_id`` names another one the
    caller can edit. ``name`` labels the network; absent, the file's own name
    or its filename's stem does.
    """
    project = resolve_owner_project(
        db, user, body.project_id, ProjectRole.EDITOR, request=request
    )
    network = register_network_path(db, Path(body.path), user, project, name=body.name)
    access = effective_role(
        user,
        project,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )
    return network_response(network, access)


@router.get("/{network_id}")
def get_network(
    auth: Annotated[Authorized[Network], Depends(require_network())],
) -> NetworkResponse:
    """Get network by ID with owner info"""
    return network_response(auth.model, auth.access)


@router.patch("/{network_id}")
def update_network(
    body: NetworkUpdate,
    auth: Annotated[Authorized[Network], Depends(require_network(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> NetworkResponse:
    """Update network properties. Demands EDITOR on the network's project."""
    network = auth.model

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

    return network_response(network, auth.access)


@router.get(
    "/{network_id}/components/{component_name}",
)
def get_component_data(
    component_name: str,
    auth: Annotated[Authorized[Network], Depends(require_network())],
    pagination: Annotated[PaginationParams, Depends()],
    search: Annotated[str | None, Query()] = None,
    name_eq: Annotated[str | None, Query()] = None,
) -> ComponentDataResponse:
    """One page of a component's static table, read straight from the record.

    No network is built for this. The record answers the page out of parquet.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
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

    return ComponentDataResponse(**page)


@router.get("/{network_id}/map")
def get_network_map(
    auth: Annotated[Authorized[Network], Depends(require_network())],
    carrier: Annotated[str | None, Query()] = None,
) -> MapGeoResponse:
    """One bus carrier's locations and branches, read straight from the record.

    No network is built for this either, and nothing here is cached server-side.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    payload = network_map(Path(auth.model.record_path), carrier)
    return MapGeoResponse(**payload)


@router.get("/{network_id}/map/metrics")
def get_network_map_metrics(
    auth: Annotated[Authorized[Network], Depends(require_network())],
    carrier: Annotated[str | None, Query()] = None,
) -> MapMetricsResponse:
    """One bus carrier's capacity statistics, read straight from the record.

    No network is built for this either, and nothing here is cached server-side.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    payload = network_map_metrics(Path(auth.model.record_path), carrier)
    return MapMetricsResponse(**payload)


@router.get("/{network_id}/map/frames")
def get_network_map_frames(
    auth: Annotated[Authorized[Network], Depends(require_network())],
    carrier: Annotated[str | None, Query()] = None,
    step: Annotated[Step | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> MapFramesResponse:
    """One bus carrier's time-varying energy balance and flow, per step.

    Read straight from the record, no network built and nothing cached
    server-side. `start`/`end` window the snapshots, inclusive/exclusive.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    payload = network_map_frames(
        Path(auth.model.record_path), carrier, step=step, start=start, end=end
    )
    return MapFramesResponse(**payload)


@router.get("/{network_id}/map/snapshots")
def get_network_map_snapshots(
    auth: Annotated[Authorized[Network], Depends(require_network())],
) -> MapSnapshotsResponse:
    """The whole snapshot axis, raw values ascending, plus its horizon.

    Read straight from the record, no network built and nothing cached
    server-side.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    payload = network_map_snapshots(Path(auth.model.record_path))
    return MapSnapshotsResponse(**payload)


@router.get("/{network_id}/map/sources")
def get_network_map_sources(
    auth: Annotated[Authorized[Network], Depends(require_network())],
) -> MapSourcesResponse:
    """The map source catalog, read straight from the record.

    No network is built for this either, and nothing here is cached server-side.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    payload = network_map_sources(Path(auth.model.record_path))
    return MapSourcesResponse(**payload)


@router.get("/{network_id}/map/values")
def get_network_map_values(
    auth: Annotated[Authorized[Network], Depends(require_network())],
    component: Annotated[str, Query()],
    source: Annotated[str, Query()],
    step: Annotated[Step | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> SourceValuesResponse:
    """One source's per-member (and, if time-varying, per-step) data.

    Read straight from the record, no network built and nothing cached
    server-side. `start`/`end` window the snapshots, inclusive/exclusive.
    """
    if auth.model.record_missing:
        raise HTTPException(404, "Network record not found")
    payload = network_source_values(
        Path(auth.model.record_path),
        component,
        source,
        step=step,
        start=start,
        end=end,
    )
    return SourceValuesResponse(**payload)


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
    auth: Annotated[Authorized[Network], Depends(require_network())],
) -> FileResponse:
    """Build the network on demand and hand it back as netCDF.

    `load_network` builds fresh on every call - records are immutable, so
    there is nothing to invalidate, and the route sits behind the expensive
    rate limit. Generated into a temp file per request and unlinked once the
    response has streamed; nothing netcdf is stored.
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
    auth: Annotated[Authorized[Network], Depends(require_network(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a network and its record."""
    message = delete_network_and_record(auth.model, db)
    return MessageResponse(message=message)
