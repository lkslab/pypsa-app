"""Chart schemas: the render request and response, and the chart wire types."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from recordstats.vocabulary import SnapshotWindow

__all__ = [
    "AttributeQuery",
    "CapacityMapQuery",
    "CarrierStyle",
    "ChartData",
    "ChartDefinition",
    "ChartFormInfo",
    "ChartLint",
    "ChartNetwork",
    "ChartRenderRequest",
    "ChartRenderResponse",
    "ChartSourceInfo",
    "ChartSpec",
    "ColorKey",
    "ConversionGraphQuery",
    "CostTreemapQuery",
    "EmissionsQuery",
    "Encoding",
    "SankeyQuery",
    "Source",
]

Source = Literal[
    "statistics",
    "attribute",
    "sankey",
    "cost_treemap",
    "capacity_map",
    "conversion_graph",
    "emissions",
]


class ChartDefinition(BaseModel):
    """A chart as data: the source, its form, the source's query and the networks."""

    model_config = ConfigDict(extra="forbid")

    source: Source
    form: str
    query: dict[str, Any]
    networks: list[str]
    facet: str | None = None


class AttributeQuery(BaseModel):
    """A component attribute, over members (bar) or time (line, heatmap)."""

    model_config = ConfigDict(extra="forbid")

    component: str = Field(
        min_length=1, description="Component type, e.g. Generator, Link, Bus."
    )
    attribute: str = Field(
        min_length=1,
        description="A numeric attribute of the component: static, input or output.",
    )
    step: Literal["M", "W", "D", "snapshot"] | None = Field(
        default=None,
        description="Time bucket for the line and heatmap forms; omitted picks one "
        "from the horizon.",
    )
    limit: int = Field(
        default=30, ge=1, le=200, description="Top members kept, by absolute value."
    )


class CapacityMapQuery(BaseModel):
    """Which capacity to draw, and for which carriers."""

    model_config = ConfigDict(extra="forbid")

    metric: Literal["optimal_capacity", "installed_capacity"] = Field(
        default="optimal_capacity",
        description="optimal_capacity needs a solved network.",
    )
    carrier: list[str] | None = Field(
        default=None, description="Keep only these carriers; unset keeps all."
    )


class ConversionGraphQuery(BaseModel):
    """The graph takes no query fields."""

    model_config = ConfigDict(extra="forbid")


class CostTreemapQuery(BaseModel):
    """The treemap takes no query fields."""

    model_config = ConfigDict(extra="forbid")


class SankeyQuery(BaseModel):
    """Which part of the balance to draw."""

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None,
        description="Focus: keep only the flows into or out of this bus carrier.",
    )
    threshold: float = Field(
        default=0.02,
        ge=0,
        lt=1,
        description=(
            "Flows under this share of their bus carrier's flow are pooled into "
            "one 'other' node per side, so every bus carrier stays balanced; a "
            "bus carrier under this share of the largest one folds away entirely."
        ),
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the balance to a snapshot range."
    )
    period: int | None = Field(
        default=None,
        description=(
            "Multi-period networks: draw this investment period alone; by "
            "default every period is drawn, one panel each."
        ),
    )


class EmissionsQuery(BaseModel):
    """Which emissions to draw."""

    model_config = ConfigDict(extra="forbid")

    threshold: float = Field(
        default=0.01,
        ge=0,
        lt=1,
        description=(
            "Sources under this share of the gross emissions are pooled into one "
            "'other sources' bar, removals likewise into 'other removals'."
        ),
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the emissions to a snapshot range."
    )
    period: int | None = Field(
        default=None,
        description=(
            "Multi-period networks: draw this investment period alone; by "
            "default every period is drawn, one panel each."
        ),
    )


class ColorKey(BaseModel):
    """A dimension and a raw id: what the client resolves colour and name from."""

    dimension: str
    value: str


class CarrierStyle(BaseModel):
    """A record carrier's own `color` and `nice_name`, theme-free."""

    color: str | None = None
    nice_name: str | None = None


class Encoding(BaseModel):
    """Which frame column sits on x, which splits series, and whether x is time."""

    x: str | None = None
    series: str | None = None
    time: bool = False
    # Server-side only, excluded from the public encoding.
    facet: str | None = Field(default=None, exclude=True)


# A chart is drawn between these heights, in pixels.
MIN_HEIGHT = 240
MAX_HEIGHT = 960
DEFAULT_HEIGHT = 360


class ChartData(BaseModel):
    """The tidy frame a source drew: column names and row-major cells."""

    columns: list[str]
    rows: list[list[str | float | None]]


class ChartSpec(BaseModel):
    """One rendered chart whose `option` is theme-neutral: series and data items
    carry `colorKey` and a raw `name` for the client to resolve.
    """

    source: str
    form: str
    option: dict[str, Any]
    height: int = DEFAULT_HEIGHT
    maps: dict[str, Any] = Field(default_factory=dict)
    unit: str | None = None
    notes: list[str] = Field(default_factory=list)
    carriers: dict[str, CarrierStyle] = Field(default_factory=dict)
    encoding: Encoding | None = None
    data: ChartData | None = None


class ChartFormInfo(BaseModel):
    """One form of a source, as the listing endpoint describes it."""

    name: str
    description: str
    max_networks: int
    needs_time: bool
    facets: bool


class ChartSourceInfo(BaseModel):
    """A source with its forms and its query's JSON schema."""

    name: str
    description: str
    forms: list[ChartFormInfo]
    query_schema: dict[str, Any]


class ChartRenderRequest(BaseModel):
    """A chart to draw: `{source, form, query, networks, facet}` plus the project.

    `form` and `query` are validated by the service, which knows the source.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    source: str = Field(..., min_length=1, max_length=64)
    form: str | None = None
    query: dict[str, Any] = Field(default_factory=dict)
    networks: list[str]
    facet: str | None = None


class ChartNetwork(BaseModel):
    """One network a chart draws: its record path and display name."""

    id: str
    name: str


class ChartLint(BaseModel):
    """What a generic chart would draw, so the agent can check before citing it."""

    x: str | None
    series: str | None
    series_count: int
    points: int
    unit: str | None
    notes: list[str]
    facet: str | None
    panels: int


class ChartRenderResponse(BaseModel):
    """A rendered chart: the canonical definition, its spec and the directive."""

    definition: ChartDefinition
    spec: ChartSpec
    networks: list[ChartNetwork]
    title: str
    directive: str
    lint: ChartLint
