"""Chart schemas: the definition union, the data kinds a chart draws, the
payload a source returns, and the render body and response.
"""

from typing import Annotated, ClassVar, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    field_validator,
    model_validator,
)

from pypsa_app.backend.schemas.chart_inputs import (
    GeometryData,
    GeometryQuery,
    GridData,
    GridQuery,
    ProjectPath,
    TableQuery,
    normalized_path,
    refuse_duplicate_files,
)
from pypsa_app.backend.schemas.chart_style import Presentation, refuse_off_form
from pypsa_app.backend.schemas.compare_rules import check_compare_rules
from recordstats import Metric, SnapshotWindow, StatisticsParams

MAX_NETWORKS = 8
MAX_MEMBERS = 12
MAX_SERIES = 24

__all__ = [
    "CHART_VARIANTS",
    "MAX_MEMBERS",
    "MAX_NETWORKS",
    "MAX_SERIES",
    "AttributeChart",
    "AttributeQuery",
    "CapacityMapChart",
    "CapacityMapQuery",
    "CarrierStyle",
    "ChartData",
    "ChartDefinition",
    "ChartLint",
    "ChartNetwork",
    "ChartPayload",
    "ChartRenderBody",
    "ChartRenderResponse",
    "ChartVariant",
    "CompareChart",
    "CompareForm",
    "CompareQuery",
    "ConversionGraphChart",
    "ConversionGraphQuery",
    "CostTreemapChart",
    "CostTreemapQuery",
    "DispatchChart",
    "DispatchQuery",
    "Encoding",
    "FormRule",
    "GeoData",
    "GeoPie",
    "GeometryChart",
    "GeometryData",
    "GraphData",
    "GraphEdge",
    "GraphNode",
    "GridChart",
    "GridData",
    "PieSlice",
    "SankeyChart",
    "SankeyData",
    "SankeyLink",
    "SankeyNode",
    "SankeyQuery",
    "Sector",
    "StatisticsChart",
    "TableChart",
    "TableData",
    "TreeData",
    "TreeNode",
]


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


class DispatchQuery(BaseModel):
    """Which carrier's dispatch to draw, over which snapshots."""

    model_config = ConfigDict(extra="forbid")

    carrier: str | None = Field(
        default=None, description="The carrier to draw; the source picks one if unset."
    )
    window: SnapshotWindow | None = Field(
        default=None,
        description="The snapshot range to ship; the whole horizon when unset.",
    )
    layout: Literal["stacked", "single"] | None = Field(
        default=None,
        description="Storage form only: power and state of charge in two stacked "
        "panels (the default) or in one.",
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
    bus_carrier: str | None = Field(
        default=None,
        description=(
            "The bus carrier whose buses get pies; unset picks AC, else the "
            "first bus carrier."
        ),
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
        default=0.01,
        ge=0,
        lt=1,
        description="Flows under this share of the total flow are left out.",
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the balance to a snapshot range."
    )


class FormRule(BaseModel, frozen=True):
    """One drawable form: what it is, whether it needs a time axis and facets."""

    description: str
    needs_time: bool = False
    facets: bool = False
    marks: bool = False
    lines: bool = False
    layout: bool = False


_TIME_NEEDED = 'Needs a time-resolved metric with groupby_time="none" or a step.'


class DurationMarks(BaseModel):
    """Reference marks on a duration curve; the frontend computes and draws them."""

    model_config = ConfigDict(extra="forbid")

    mean: bool = Field(
        default=False, description="A dashed line at each series' mean, with its value."
    )
    above: list[float] = Field(
        default_factory=list,
        max_length=4,
        description="Thresholds; each draws a line and the share of snapshots "
        "above it.",
    )
    below: list[float] = Field(
        default_factory=list,
        max_length=4,
        description="Thresholds; each draws a line and the share of snapshots "
        "below it.",
    )


class StatisticsChart(Presentation):
    """Any statistic, drawn as one of six cartesian forms over up to eight networks."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "Any statistic. Dimensions map to axes by one rule: time (or the first "
        "groupby column) on x, the next dimension as series; more than two is "
        "refused."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "bar": FormRule(
            lines=True,
            description="Bars: time (or the first groupby column) on x, the next "
            "dimension as series.",
            facets=True,
        ),
        "stacked_bar": FormRule(
            lines=True, description="Bars with the series stacked.", facets=True
        ),
        "line": FormRule(
            lines=True, description="Lines of the statistic.", facets=True
        ),
        "area": FormRule(
            lines=True, description="Stacked areas of the statistic.", facets=True
        ),
        "duration_curve": FormRule(
            lines=True,
            description="Each series sorted descending over the share of snapshots "
            f"(0-100 %). {_TIME_NEEDED}",
            needs_time=True,
            facets=True,
            marks=True,
        ),
        "heatmap": FormRule(
            description="Time on x, one row per series value, colour by value. "
            f"{_TIME_NEEDED}",
            needs_time=True,
        ),
    }

    source: Literal["statistics"]
    form: Literal["bar", "stacked_bar", "line", "area", "duration_curve", "heatmap"] = (
        "bar"
    )
    query: StatisticsParams
    networks: list[str] = Field(min_length=1, max_length=MAX_NETWORKS)
    facet: str | None = Field(
        default=None,
        description="Split into small multiples, one panel per value of `network` "
        "or a groupby column.",
    )
    fold: int | None = Field(
        default=None,
        ge=1,
        le=MAX_SERIES - 1,
        description="Keep the top n series (or x values, without a series) by "
        "absolute total and sum the rest into one `Other`. For additive "
        "metrics only.",
    )
    marks: DurationMarks | None = Field(
        default=None,
        description="Mean line and threshold shares on a duration_curve; drawn "
        "by the frontend. Refused on other forms.",
    )

    @model_validator(mode="after")
    def _check_facet_and_marks(self) -> Self:
        if self.facet is not None:
            refuse_off_form(self, "facets", "")
        if self.marks is not None:
            refuse_off_form(self, "marks", "draws no marks")
        return self


Sector = Literal[
    "Power", "Heat", "Transport", "Industry", "Hydrogen", "Fuels", "Carbon", "Other"
]
CompareForm = Literal["stacked", "delta", "dots", "lines", "scorecard"]


class CompareQuery(BaseModel):
    """What each compared member measures and how the members are set side by side."""

    model_config = ConfigDict(extra="forbid")

    metric: Metric = Field(
        default="system_cost", description="The statistic measured in every member."
    )
    by: Literal["sector", "carrier", "bus_carrier", "cost_type", "none"] = Field(
        default="sector",
        description="What the measure splits into; `cost_type` only with "
        "`system_cost`.",
    )
    bus_carrier: str | list[str] | None = Field(
        default=None, description="Keep only these bus carriers."
    )
    carrier: str | list[str] | None = Field(
        default=None, description="Keep only these carriers."
    )
    sector: list[Sector] | None = Field(
        default=None, description="Keep only these sectors."
    )
    components: list[str] | None = Field(
        default=None, description="Keep only these component types."
    )
    direction: Literal["supply", "withdrawal", "both"] | None = Field(
        default=None,
        description="Which side of the balance, for `energy_balance` only.",
    )
    storage: bool = Field(
        default=False, description="Storage energy in MWh instead of power."
    )
    relative: Literal["absolute", "share", "change", "percent_change"] = Field(
        default="absolute",
        description="`share` of the member total (stacked only); `change` and "
        "`percent_change` against the reference (delta and dots only), the "
        "percentage taken of the reference's net total.",
    )
    reference: str | None = Field(
        default=None,
        description="The member's record path that changes are measured "
        "against; the first member by default.",
    )
    curve: Literal["duration", "monthly"] = Field(
        default="duration", description="The curve a `lines` chart draws."
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the measure to a snapshot range."
    )
    period: int | None = Field(
        default=None,
        description="An investment period; each member's last by default.",
    )


class CompareChart(Presentation):
    """One metric across two to twelve members, set side by side."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "One metric across members. `networks` holds two to twelve members in "
        "order; the first is the reference unless `query.reference` names "
        "another."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "stacked": FormRule(
            lines=True,
            description="One stacked bar per member, split by `query.by`.",
            facets=True,
        ),
        "delta": FormRule(
            description="Each member's difference to the reference, split by "
            "`query.by`.",
            facets=True,
        ),
        "dots": FormRule(description="One dot per member for each part of `query.by`."),
        "lines": FormRule(
            lines=True,
            description=f"One curve per member over time. {_TIME_NEEDED}",
            needs_time=True,
        ),
        "scorecard": FormRule(description="The members' totals as a table of numbers."),
    }

    source: Literal["compare"]
    form: CompareForm = "stacked"
    query: CompareQuery = Field(default_factory=CompareQuery)
    networks: list[str] = Field(min_length=2, max_length=MAX_MEMBERS)
    labels: dict[str, str] | None = Field(
        default=None,
        description="Display names of members by network id; a member missing "
        "here keeps its record name.",
    )
    facet: Literal["sector", "carrier", "bus_carrier", "horizon"] | None = Field(
        default=None,
        description="Split into small multiples, one panel per value.",
    )
    fold: int | None = Field(
        default=None,
        ge=1,
        le=MAX_SERIES - 1,
        description="Keep the top n series by absolute total and sum the rest "
        "into one `Other`.",
    )

    @model_validator(mode="after")
    def _check_facet_and_compare_rules(self) -> Self:
        if self.facet is not None:
            refuse_off_form(self, "facets", "")
        check_compare_rules(self)
        return self


class AttributeChart(Presentation):
    """A component attribute of one network, over its members or over time."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "Any numeric attribute of a component type (static, input or output). "
        "bar: one bar per component over the whole horizon, top `limit` by "
        "absolute value. line: the attribute aggregated over components per "
        "step. heatmap: the top `limit` components per step."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "bar": FormRule(
            lines=True,
            description="One bar per component over the whole horizon, top `limit` "
            "by absolute value.",
        ),
        "line": FormRule(
            lines=True, description="The attribute aggregated over components per step."
        ),
        "heatmap": FormRule(
            description="The top `limit` components per step, colour by value."
        ),
    }

    source: Literal["attribute"]
    form: Literal["bar", "line", "heatmap"] = "bar"
    query: AttributeQuery
    networks: list[str] = Field(min_length=1, max_length=1)


class DispatchChart(Presentation):
    """The dispatch of one carrier's storage or generators over time."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "Dispatch time series of one carrier in one network: storage charge, "
        "discharge and state of charge, or generator output. Needs a time axis "
        "and exactly one network."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "storage": FormRule(
            lines=True,
            description="Discharge and charge per snapshot with the state of "
            "charge; `layout` picks stacked panels or one.",
            needs_time=True,
            layout=True,
        ),
        "generator": FormRule(
            lines=True, description="Generator output per snapshot.", needs_time=True
        ),
    }

    source: Literal["dispatch"]
    form: Literal["storage", "generator"] = "storage"
    query: DispatchQuery
    networks: list[str] = Field(min_length=1, max_length=1)

    @model_validator(mode="after")
    def _check_layout(self) -> Self:
        if self.query.layout is not None:
            refuse_off_form(self, "layout", "takes no layout")
        return self


class SankeyChart(Presentation):
    """The energy balance of one network as a sankey."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "Energy flows of one network as a sankey: carriers supplying and "
        "drawing from each bus carrier, summed over the window. bus_carrier "
        "focuses one carrier, threshold drops the smallest flows."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "sankey": FormRule(
            description="Energy flows of one network: carriers supplying and "
            "drawing from each bus carrier, summed over the window."
        )
    }

    source: Literal["sankey"]
    form: Literal["sankey"] = "sankey"
    query: SankeyQuery = SankeyQuery()
    networks: list[str] = Field(min_length=1, max_length=1)


class CostTreemapChart(Presentation):
    """The system cost of one network as a treemap."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "System cost of one network as a treemap: bus carriers outside, "
        "carriers inside, sized by cost. Revenues get a panel of their own."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "cost_treemap": FormRule(
            description="System cost of one network: bus carriers outside, "
            "carriers inside, sized by cost."
        )
    }

    source: Literal["cost_treemap"]
    form: Literal["cost_treemap"] = "cost_treemap"
    query: CostTreemapQuery = CostTreemapQuery()
    networks: list[str] = Field(min_length=1, max_length=1)


class CapacityMapChart(Presentation):
    """The capacity of one network as pies on a map."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "Capacity of one network as a pie per bus on a map, sliced "
        "by carrier. metric picks optimal or installed capacity, carrier "
        "keeps some carriers, bus_carrier picks which buses get pies (AC by "
        "default). Buses without valid coordinates are not drawn."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "capacity_map": FormRule(
            description="Capacity of one network as a pie per bus on a map, "
            "sliced by carrier."
        )
    }

    source: Literal["capacity_map"]
    form: Literal["capacity_map"] = "capacity_map"
    query: CapacityMapQuery = CapacityMapQuery()
    networks: list[str] = Field(min_length=1, max_length=1)


class ConversionGraphChart(Presentation):
    """The carrier topology of one network as a graph."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "What converts into what in one network: bus carriers as hubs, with "
        "the generator, storage and conversion-link carriers between them. "
        "Structure only, no numbers."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "conversion_graph": FormRule(
            description="What converts into what in one network: bus carriers as "
            "hubs, with the generator, storage and link carriers between them."
        )
    }

    source: Literal["conversion_graph"]
    form: Literal["conversion_graph"] = "conversion_graph"
    query: ConversionGraphQuery = ConversionGraphQuery()
    networks: list[str] = Field(min_length=1, max_length=1)


class GridChart(Presentation):
    """A gridded variable of one NetCDF or GeoTIFF input file, drawn as cells."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "A gridded variable of one NetCDF or GeoTIFF input file as coloured "
        "cells on a map. reduce picks a position or label per extra dimension, "
        "band a GeoTIFF band, window frames it, bands and range shape the "
        "colour scale, classes group an integer GeoTIFF's codes into categories."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "cells": FormRule(
            description="One rectangle per cell, coloured by value or class on a map."
        )
    }

    source: Literal["grid"]
    form: Literal["cells"] = "cells"
    query: GridQuery
    files: list[ProjectPath] = Field(min_length=1, max_length=1)

    _distinct_files = field_validator("files")(refuse_duplicate_files)


class GeometryChart(Presentation):
    """Features of a vector input file, optionally joined to a table."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "Features of a GeoJSON or CSV input file on a map: polygons coloured "
        "by a value (optionally joined from a second table file), points or "
        "lines. category splits points into series."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "choropleth": FormRule(description="Polygons coloured by a value."),
        "points": FormRule(
            description="Points, coloured by value or split by category."
        ),
        "lines": FormRule(description="Lines, coloured by value."),
    }

    source: Literal["geometry"]
    form: Literal["choropleth", "points", "lines"] = "choropleth"
    query: GeometryQuery
    files: list[ProjectPath] = Field(min_length=1, max_length=2)

    _distinct_files = field_validator("files")(refuse_duplicate_files)

    @model_validator(mode="after")
    def _check_join_and_category(self) -> Self:
        files = [normalized_path(p) for p in self.files]
        join = self.query.join
        if join is None and len(files) > 1:
            msg = "a second file needs query.join naming it"
            raise ValueError(msg)
        if join is not None and files[1:] != [normalized_path(join.file)]:
            msg = "query.join.file must be the chart's second file (files[1])"
            raise ValueError(msg)
        if self.query.category is not None and self.form != "points":
            msg = f"category works on the 'points' form, not {self.form!r}"
            raise ValueError(msg)
        return self


class TableChart(Presentation):
    """A table of one input file, drawn as a cartesian form."""

    model_config = ConfigDict(extra="forbid")

    DESCRIPTION: ClassVar[str] = (
        "A CSV or NetCDF input file as a table: x, series and value columns "
        "drawn as bars, lines, areas or a heatmap, with filters and an "
        "aggregate for rows that share a key."
    )
    FORMS: ClassVar[dict[str, FormRule]] = {
        "bar": FormRule(
            lines=True,
            description="Bars: x on the axis, series side by side.",
            facets=True,
        ),
        "stacked_bar": FormRule(
            lines=True, description="Bars with the series stacked.", facets=True
        ),
        "line": FormRule(lines=True, description="Lines over x.", facets=True),
        "area": FormRule(lines=True, description="Stacked areas over x.", facets=True),
        "heatmap": FormRule(description="x by series as a grid, colour by value."),
    }

    source: Literal["table"]
    form: Literal["bar", "stacked_bar", "line", "area", "heatmap"] = "bar"
    query: TableQuery
    files: list[ProjectPath] = Field(min_length=1, max_length=1)

    _distinct_files = field_validator("files")(refuse_duplicate_files)
    facet: str | None = Field(
        default=None,
        description="Split into small multiples, one panel per value of a column.",
    )

    @model_validator(mode="after")
    def _check_facet(self) -> Self:
        if self.facet is not None:
            refuse_off_form(self, "facets", "")
        return self


# The `type` statement gives the union one `ChartDefinition` component.
type ChartDefinition = Annotated[
    StatisticsChart
    | CompareChart
    | AttributeChart
    | DispatchChart
    | SankeyChart
    | CostTreemapChart
    | CapacityMapChart
    | ConversionGraphChart
    | GridChart
    | GeometryChart
    | TableChart,
    Discriminator("source"),
]

# The variant classes, so `DESCRIPTION`, `FORMS` and `networks` read off them typed.
type ChartVariant = type[
    StatisticsChart
    | CompareChart
    | AttributeChart
    | DispatchChart
    | SankeyChart
    | CostTreemapChart
    | CapacityMapChart
    | ConversionGraphChart
    | GridChart
    | GeometryChart
    | TableChart
]

CHART_VARIANTS: tuple[ChartVariant, ...] = (
    StatisticsChart,
    CompareChart,
    AttributeChart,
    DispatchChart,
    SankeyChart,
    CostTreemapChart,
    CapacityMapChart,
    ConversionGraphChart,
    GridChart,
    GeometryChart,
    TableChart,
)


class CarrierStyle(BaseModel):
    """A record carrier's own `color` and `nice_name`, theme-free."""

    color: str | None = None
    nice_name: str | None = None


class SeriesSpec(BaseModel):
    """One series' axis, unit and colouring carrier."""

    axis: Literal["primary", "secondary"] = "primary"
    unit: str | None = None
    carrier: str | None = None


class ReferenceLine(BaseModel):
    """A line on a table chart, `"mean"` computed by the client."""

    value: float | str = Field(
        description='A number, `"mean"` on a horizontal line, or a category label '
        "or ISO time on a vertical one."
    )
    orientation: Literal["horizontal", "vertical"] = "horizontal"
    axis: Literal["primary", "secondary"] = "primary"
    label: str | None = None
    share: Literal["above", "below"] | None = None
    series: str | None = None


class Encoding(BaseModel):
    """Which table column sits on x, which splits series, whether x is time, and
    which column splits the chart into panels.

    `series_specs` is keyed by series value, `reference_lines` draws on the
    plot, and `layout` "stacked" puts primary-axis series in an upper grid and
    secondary-axis series in a lower one sharing x.
    """

    x: str | None = None
    series: str | None = None
    time: bool = False
    facet: str | None = None
    series_specs: dict[str, SeriesSpec] = Field(default_factory=dict)
    reference_lines: list[ReferenceLine] = Field(default_factory=list)
    layout: Literal["overlay", "stacked"] = "overlay"


class TableData(BaseModel):
    """A tidy table in frame order: columns, row-major cells and the encoding.

    Timestamps are ISO strings, missing and non-finite numbers `null`. Nothing
    is sorted or pivoted: the duration curve sorts and the heatmap pivots on
    the client.
    """

    kind: Literal["table"] = "table"
    columns: list[str]
    rows: list[list[str | float | None]]
    encoding: Encoding


class SankeyNode(BaseModel):
    """A sankey node: its unique name and the dimension and id it is coloured by."""

    name: str
    dimension: Literal["carrier", "bus_carrier"]
    id: str


class SankeyLink(BaseModel):
    """A flow of `value` from `source` to `target`, coloured by `carrier`."""

    source: str
    target: str
    value: float
    carrier: str


class SankeyData(BaseModel):
    """Nodes in first-seen edge order, links and returns by descending value.

    `returns` are the edges cut to break loops, with their real target; the
    client draws them as return pipes.
    """

    kind: Literal["sankey"] = "sankey"
    nodes: list[SankeyNode]
    links: list[SankeyLink]
    returns: list[SankeyLink] = Field(default_factory=list)


class TreeNode(BaseModel):
    """A treemap node: a leaf carries a signed `value`, a group its `children`."""

    name: str
    dimension: str
    value: float | None = None
    children: list["TreeNode"] = Field(default_factory=list)


class TreeData(BaseModel):
    """A treemap as one root whose groups hold the valued leaves."""

    kind: Literal["tree"] = "tree"
    root: TreeNode


class GraphNode(BaseModel):
    """A graph node at a layout position: `name` is the unique display name,
    `id` the raw carrier it is coloured by.
    """

    name: str
    kind: Literal["bus", "link", "generator", "storage"]
    dimension: Literal["carrier", "bus_carrier"]
    id: str
    x: float
    y: float


class GraphEdge(BaseModel):
    """A directed edge between two node names, coloured by the bus carrier."""

    source: str
    target: str
    bus_carrier: str


class GraphSector(BaseModel):
    """A sector's region: an axis-aligned ellipse in the nodes' coordinates."""

    name: Sector
    cx: float
    cy: float
    rx: float
    ry: float


class GraphData(BaseModel):
    """A laid-out graph: nodes with positions in layout units and its edges.

    `sectors` holds one ellipse per sector when the graph spans two or more, else
    nothing.
    """

    kind: Literal["graph"] = "graph"
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    sectors: list[GraphSector] = Field(default_factory=list)


class PieSlice(BaseModel):
    """One carrier's positive share of a pie."""

    carrier: str
    value: float


class GeoPie(BaseModel):
    """A pie at a bus's coordinates."""

    bus: str
    lon: float
    lat: float
    slices: list[PieSlice]


class GeoData(BaseModel):
    """Pies on a map; the client picks the outline under them from the pies' bounds."""

    kind: Literal["geo"] = "geo"
    pies: list[GeoPie]


type ChartData = Annotated[
    TableData | SankeyData | TreeData | GraphData | GeoData | GridData | GeometryData,
    Discriminator("kind"),
]


class ChartPayload(BaseModel):
    """What a source returns and the cache stores: the data plus its unit, notes
    and the carrier styles the data names.
    """

    data: ChartData
    unit: str | None = None
    title: str | None = None
    notes: list[str] = Field(default_factory=list)
    carriers: dict[str, CarrierStyle] = Field(default_factory=dict)
    reference: str | None = Field(
        default=None, description="A compare chart's reference member (its id)."
    )
    ordinal: bool = Field(
        default=False,
        description="A compare chart's members have distinct horizons rising in "
        "member order.",
    )

    def with_reference_lines(self, lines: list[ReferenceLine]) -> "ChartPayload":
        """A copy drawing `lines` after its own; only a table has reference lines."""
        data = self.data
        if not lines or not isinstance(data, TableData):
            return self
        encoding = data.encoding.model_copy(
            update={"reference_lines": [*data.encoding.reference_lines, *lines]}
        )
        return self.model_copy(
            update={"data": data.model_copy(update={"encoding": encoding})}
        )


class ChartRenderBody(BaseModel):
    """A chart to draw: the definition plus the project whose networks it names."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    definition: ChartDefinition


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
    """A rendered chart: the canonical definition, the payload flattened in,
    the networks' names, the title, the directive and the lint.
    """

    definition: ChartDefinition
    data: ChartData
    unit: str | None = None
    notes: list[str] = Field(default_factory=list)
    carriers: dict[str, CarrierStyle] = Field(default_factory=dict)
    reference: str | None = None
    ordinal: bool = False
    networks: list[ChartNetwork]
    title: str
    credit: str | None = None
    directive: str
    lint: ChartLint
