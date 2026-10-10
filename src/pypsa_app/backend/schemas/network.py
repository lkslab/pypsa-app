"""Network response schemas"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.utils.validation import ExternalHttpUrl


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
    # Per-type counts of the clashing names pypsa suffixed, null when nothing clashed.
    rename_note: str | None = None

    # Provenance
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


class ComponentDataResponse(BaseModel):
    component: str
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int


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
    geometry: list[list[list[float]] | None]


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
    """The map lens' payload for one bus carrier.

    See `services.statistics.geo.network_map`.
    """

    carrier: str | None
    carriers: list[str]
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

    See `services.map.metrics.network_map_metrics`.
    """

    carrier: str | None
    has_results: bool
    units: dict[str, str]
    transmission_carriers: list[str]
    buses: MapBusMetrics
    branches: MapBranchMetrics


class MapHorizon(BaseModel):
    start: str
    end: str
    count: int


class MapFrameSteps(BaseModel):
    start: list[str]
    weight: list[float]


class MapFrameBuses(BaseModel):
    bus: list[str]
    carrier: list[str]
    energy: list[list[float | None]]  # energy[k][j]: step k, row j


class MapFrameBranches(BaseModel):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    flow: list[list[float | None]]  # flow[k][i]: step k, row i


class MapFramesResponse(BaseModel):
    """Time-varying energy balance and flow for one bus carrier, per step.

    See `services.map.frames.network_map_frames`.
    """

    carrier: str | None
    has_results: bool
    datetime: bool
    step: Literal["all", "M", "W", "D", "snapshot"]
    units: dict[str, str]
    horizon: MapHorizon | None
    transmission_carriers: list[str]
    steps: MapFrameSteps
    buses: MapFrameBuses
    branches: MapFrameBranches


class MapSnapshotsResponse(BaseModel):
    """The whole snapshot axis, raw values ascending, plus its horizon.

    See `services.statistics.time.network_map_snapshots`.
    """

    datetime: bool
    horizon: MapHorizon | None
    snapshots: list[str]


class SourceEntry(BaseModel):
    """One selectable map source, catalog metadata only - no values.

    See `services.map.catalog.SourceEntry`.
    """

    name: str
    location: Literal["statistic", "static", "input", "output"]
    unit: str | None
    default: float | str | bool | None
    dtype: Literal["numeric", "categorical"]
    signed: bool
    time_varying: bool
    aggregation: Literal["sum", "mean"] | None


class MapSourcesResponse(BaseModel):
    """The whole map source catalog for one network: statistics plus attributes.

    See `services.map.catalog.network_map_sources`.
    """

    statistics: dict[str, list[SourceEntry]]
    attributes: dict[str, list[SourceEntry]]


class SourceValuesResponse(BaseModel):
    """One source's actual per-member (and, if time-varying, per-step) data.

    See `services.map.catalog.network_source_values`.
    """

    component: str
    source: str
    unit: str | None
    dtype: Literal["numeric", "categorical"]
    time_varying: bool
    aggregation: Literal["sum", "mean"] | None
    datetime: bool
    step: Literal["all", "M", "W", "D", "snapshot"]
    horizon: MapHorizon | None
    steps: MapFrameSteps | None
    name: list[str]
    values: list[list[float | str | None]]


class NetworkEntry(BaseModel):
    """One network in a project's listing.

    `path` is the record path, or the source file's path while the network is
    converting or failed and has no record yet.
    """

    path: str
    state: Literal["ready", "converting", "failed"]
    name: str
    error: str | None = None
    run_id: UUID | None = None
    source_path: str | None = None
    version: str | None = None
    origin: Literal["converted", "upload", "workflow"]


class ProjectNetworkListResponse(BaseModel):
    data: list[NetworkEntry]


class NetworkDetail(NetworkEntry):
    """A ready network's listing entry plus what its record says about itself."""

    rename_note: str | None = None
    dimensions: DimensionsInfo | None = None
    components_count: dict[str, int] | None = None
    meta: dict[str, Any] | None = None
    facets: dict[str, Any] | None = None
    tags: list[str | dict[str, Any]] | None = None
    effective_role: ProjectRole


class NetworkUploadUrlRequest(BaseModel):
    """Add the network file at `url` to the project's `networks/` folder."""

    url: ExternalHttpUrl
