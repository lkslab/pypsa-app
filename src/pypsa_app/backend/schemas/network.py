"""Network response schemas"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.common import ListMeta


class DimensionInfo(BaseModel):
    count: int
    start: datetime | None = None
    end: datetime | None = None
    freq: str | None = None


class DimensionsInfo(BaseModel):
    timesteps: DimensionInfo
    periods: DimensionInfo
    scenarios: DimensionInfo


class NetworkResponse(BaseModel):
    """Network API response"""

    id: UUID
    created_at: datetime
    update_history: list[Any] | None = None
    filename: str
    record_size: int | None = None
    record_path: str | None = None
    record_missing: bool = False

    # PyPSA Network metadata
    name: str | None = None
    dimensions: DimensionsInfo | None = None
    components_count: dict[str, int] | None = None
    meta: dict[str, Any] | None = None
    facets: dict[str, Any] | None = None

    # Ownership and provenance
    owner: UserPublicResponse
    source_run_id: UUID | None = None
    project_id: UUID
    # The caller's role on the network's project, stamped by the route/service
    # that resolved it rather than recomputed from a raw project_id.
    effective_role: ProjectRole

    # Model properties
    tags: list[str | dict[str, Any]] | None = None

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _hide_internal_record_path(self) -> "NetworkResponse":
        self.record_path = None
        return self


class NetworkListMeta(ListMeta):
    """Extended pagination meta with network-specific fields"""

    owners: list[UserPublicResponse] | None = None


class NetworkListResponse(BaseModel):
    data: list[NetworkResponse]
    meta: NetworkListMeta


class NetworkUpdate(BaseModel):
    """The one field an editor can change directly. A network's project is
    fixed at creation, so moving it between projects is not exposed here."""

    name: str | None = None


class NetworkRegisterRequest(BaseModel):
    """A network file on this machine to adopt by path. Local mode only."""

    path: str
    # Absent means the caller's personal project.
    project_id: UUID | None = None


class ComponentDataResponse(BaseModel):
    component: str
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int


class MapCarrier(BaseModel):
    name: str
    buses: int
    branches: int


class MapLocations(BaseModel):
    name: list[str]
    bus: list[str]
    x: list[float]
    y: list[float]
    country: list[str | None]
    v_nom: list[float | None]


class MapEdges(BaseModel):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    loc0: list[str]
    loc1: list[str]
    x0: list[float]
    y0: list[float]
    x1: list[float]
    y1: list[float]
    capacity: list[float | None]
    length: list[float | None]


class MapUnitGroup(BaseModel):
    component: str
    carrier: str
    count: int
    capacity: float | None


class MapConversion(BaseModel):
    name: str
    carrier: str | None
    from_carrier: str
    to_carrier: str
    capacity: float | None


class MapGeoResponse(BaseModel):
    """The map lens' payload for one bus carrier. See `services.map_geo.network_map`."""

    carrier: str | None
    carriers: list[MapCarrier]
    dropped: int
    locations: MapLocations
    edges: MapEdges
    units: dict[str, list[MapUnitGroup]]
    conversions: dict[str, list[MapConversion]]


class MapBusMetrics(BaseModel):
    bus: list[str]
    carrier: list[str]
    installed_capacity: list[float | None]
    optimal_capacity: list[float | None] | None
    expanded_capacity: list[float | None] | None
    capex: list[float | None] | None


class MapBranchMetrics(BaseModel):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    nominal_capacity: list[float | None]
    optimal_capacity: list[float | None] | None
    expanded_capacity: list[float | None] | None


class MapMetricsResponse(BaseModel):
    """Capacity statistics for one bus carrier.

    See `services.map_metrics.network_map_metrics`.
    """

    carrier: str | None
    has_results: bool
    units: dict[str, str]
    transmission_carriers: list[str]
    buses: MapBusMetrics
    branches: MapBranchMetrics
