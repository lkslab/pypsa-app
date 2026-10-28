"""Chart schemas: the render request and response, and the chart wire types."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from recordstats.vocabulary import Metric, SnapshotWindow, StatisticsParams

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
    "CompareQuery",
    "ConversionGraphQuery",
    "ConversionSankeyQuery",
    "CostTreemapQuery",
    "DispatchQuery",
    "DurationMarks",
    "EmissionHistoryQuery",
    "EmissionsQuery",
    "Encoding",
    "EnergyBalanceQuery",
    "PriceMapQuery",
    "ResourceLayer",
    "ResourceMapQuery",
    "SankeyQuery",
    "Source",
    "StatisticsChartQuery",
    "TechnologyCostsQuery",
    "WindowBox",
    "WindowCountries",
    "WindowRegion",
]

Source = Literal[
    "statistics",
    "attribute",
    "sankey",
    "cost_treemap",
    "capacity_map",
    "conversion_graph",
    "conversion_sankey",
    "dispatch",
    "emissions",
    "resource_map",
    "price_map",
    "plant_fleet",
    "compare",
    "emission_history",
    "energy_balance",
    "industry_heat",
    "technology_costs",
    "technology_assumptions",
]


# The series a chart draws at most; a fold keeps fewer.
MAX_SERIES = 24


class DurationMarks(BaseModel):
    """What a duration curve marks: its mean, and the share of snapshots at or
    above / at or below each threshold, in the metric's unit."""

    model_config = ConfigDict(extra="forbid")

    mean: bool = False
    above: list[float] = Field(default_factory=list, max_length=4)
    below: list[float] = Field(default_factory=list, max_length=4)


class StatisticsChartQuery(StatisticsParams):
    """The statistics source's query: the statistics params plus the chart's
    own knobs, which the engine never sees."""

    marks: DurationMarks | None = Field(
        default=None,
        description=(
            "duration_curve only: mark the mean and the share of snapshots at or "
            "above / at or below thresholds given in the metric's unit."
        ),
    )
    fold: int | None = Field(
        default=None,
        ge=2,
        le=MAX_SERIES - 1,
        description=(
            "Keep the N largest series (by summed magnitude) and sum the rest "
            "as Other, for a statistic with more series than a chart draws."
        ),
    )


class ChartDefinition(BaseModel):
    """A chart as data: the source, its form, the source's query and the networks.

    An input source (`resource_map`) draws a run's files, not a network, and
    carries an empty `networks`.
    """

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
    """Which capacity to draw, for which carriers and sectors."""

    model_config = ConfigDict(extra="forbid")

    metric: Literal["optimal_capacity", "installed_capacity", "expanded_capacity"] = (
        Field(
            default="optimal_capacity",
            description=(
                "optimal_capacity and expanded_capacity (optimal less installed) "
                "need a solved network."
            ),
        )
    )
    carrier: list[str] | None = Field(
        default=None, description="Keep only these carriers; unset keeps all."
    )
    sector: list[str] | None = Field(
        default=None,
        description=(
            "The sectors the pies hold (Power, Heat, Transport, Industry, "
            "Hydrogen, Fuels, Carbon, Other; `all` for every one), their "
            "converters within a site and their pipelines between sites "
            "included; unset, a sector-coupled model draws its power sector."
        ),
    )


class PriceMapQuery(BaseModel):
    """Which bus carrier to price."""

    model_config = ConfigDict(extra="forbid")

    bus_carrier: str | None = Field(
        default=None,
        description="The bus carrier priced; unset prices the electricity one.",
    )


class WindowBox(BaseModel):
    """A lon/lat window: west, south, east, north in degrees."""

    model_config = ConfigDict(extra="forbid")

    bbox: tuple[float, float, float, float] = Field(
        description="[west, south, east, north] in degrees (EPSG:4326)."
    )


class WindowRegion(BaseModel):
    """A window named by a shape of the run: a country code or a model region."""

    model_config = ConfigDict(extra="forbid")

    region: str = Field(
        min_length=1,
        description="A country code of the run (DE, IT, ...) or the name of one "
        "of its model regions (a bus name).",
    )


class WindowCountries(BaseModel):
    """A window framing a list of countries, the data focused on them."""

    model_config = ConfigDict(extra="forbid")

    countries: list[str] = Field(
        min_length=1,
        max_length=60,
        description="ISO country codes (DE, ES, NO, ...), as the study's "
        "`countries` spec names them.",
    )


ResourceLayer = Literal[
    "co2_storage",
    "salt_caverns",
    "capacity_factor",
    "land_availability",
    "power_plants",
    "grid",
    "plants_on_grid",
    "potential",
    "built_up",
    "cell_capacity_factor",
    "existing_plants",
    "existing_grid",
    "population",
    "land_cover",
    "industry_sites",
    "dh_areas",
    "geothermal_temperature",
]
ResourceTech = Literal[
    "onwind",
    "offwind",
    "offwind-ac",
    "offwind-dc",
    "offwind-float",
    "solar",
    "solar-hsat",
]


class ResourceMapQuery(BaseModel):
    """Which input layer to draw, from which run's files, over which window."""

    model_config = ConfigDict(extra="forbid")

    layer: ResourceLayer = Field(
        description=(
            "co2_storage: geological CO2 storage sites (CO2Stop) as the run "
            "reads them, coloured by kind; salt_caverns: salt structures fit "
            "for hydrogen caverns, shaded by storage per km2; capacity_factor: "
            "the mean capacity factor of `tech` per weather cell, values printed "
            "at region scale, or per model region with by=region; potential: "
            "the capacity of `tech` each model region could host (GW), as the "
            "model bounds it; land_availability: the land open to `tech` after "
            "the run's exclusions, per weather cell at country and continent "
            "scale and at the excluder's 100 m at region scale; power_plants: "
            "the existing plants of the run's plant list as circles sized by "
            "capacity and coloured by fuel; grid: the transmission lines, DC "
            "links and (at region scale) substations of the run's base network; "
            "plants_on_grid: both, for a region. Nine layers need no run, read "
            "from the app's dataset store and leave `run` empty: built_up, the "
            "CORINE urban and industrial land; cell_capacity_factor, the mean "
            "capacity factor of `tech` per weather cell of the `cutout`; "
            "existing_plants, the powerplantmatching list's plants in service "
            "(the workflow's powerplants_filter); "
            "existing_grid, the prebuilt OpenStreetMap transmission grid; "
            "population, the people per km2 of each NUTS3 region (ADM1 for BA, "
            "MD, UA, XK), the regions the model splits each country's demand by; "
            "land_cover, the CORINE land cover in groups with the classes `tech` "
            "(onwind, solar, solar-hsat) may not use faded and hatched, and for "
            "onwind the 1 km ring it keeps from built-up land; industry_sites, "
            "the industrial sites (EU ETS verified emissions, GB from the NAEI "
            "point sources; power and heat left out) as circles sized by CO2 "
            "and coloured by sector: steel, cement, chemicals, refining and the "
            "rest; dh_areas, the district heating areas the model takes its heat "
            "networks from, shaded by heat demand per km2; geothermal_temperature, "
            "the rock temperature at `depth_km` below ground (Limberger et al.), "
            "per 0.1 degree cell."
        )
    )
    tech: ResourceTech = Field(
        default="onwind",
        description="The technology capacity_factor, potential and "
        "land_availability show: onwind, offwind (all offshore kinds), "
        "offwind-ac, offwind-dc, offwind-float, solar, solar-hsat.",
    )
    run: str = Field(
        default="",
        max_length=200,
        description="The run name whose resources/ folder holds the files; "
        "empty for a run without a name.",
    )
    window: WindowBox | WindowRegion | WindowCountries | None = Field(
        default=None,
        description="What the map frames: a bbox, a country or a model region, "
        "or a list of countries; unset frames the whole model (for the layers "
        "that need no run, the fork's default countries).",
    )
    regions: bool = Field(
        default=False,
        description="Also draw the model region borders the layer is summed into.",
    )
    by: Literal["cell", "region"] = Field(
        default="cell",
        description="capacity_factor only: per weather cell, or per model "
        "region as the model sees it (each region filled by its mean).",
    )
    cutout: str | None = Field(
        default=None,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
        description="cell_capacity_factor only: the weather cutout "
        "(europe-2013-sarah3-era5, europe-2018-era5, ...); unset takes the "
        "workflow's default.",
    )
    depth_km: Literal[2, 3, 5] = Field(
        default=3,
        description="geothermal_temperature only: the depth below ground in "
        "km: 2 (shallow hydrothermal heat), 3 (the model's hydrothermal limit) "
        "or 5 (enhanced geothermal for power).",
    )


class PlantFleetQuery(BaseModel):
    """Which countries' existing capacity to count."""

    model_config = ConfigDict(extra="forbid")

    window: WindowBox | WindowRegion | WindowCountries | None = Field(
        default=None,
        description="Whose plants: a list of countries, a country (region) or "
        "a bbox; unset counts the fork's default countries.",
    )


class EmissionHistoryQuery(BaseModel):
    """Whose greenhouse gas history to draw, and which gases."""

    model_config = ConfigDict(extra="forbid")

    window: WindowBox | WindowRegion | WindowCountries | None = Field(
        default=None,
        description="Whose emissions, summed: a list of countries or a country "
        "(region); unset sums the fork's default countries. A bbox counts the "
        "countries it touches.",
    )
    gas: Literal["ghg", "co2"] = Field(
        default="ghg",
        description="ghg: all greenhouse gases in CO2 equivalent; co2: CO2 "
        "alone, the scope the model's CO2 cap counts by default.",
    )


class EnergyBalanceQuery(BaseModel):
    """Whose final energy use to draw, in which year and split how."""

    model_config = ConfigDict(extra="forbid")

    window: WindowBox | WindowRegion | WindowCountries | None = Field(
        default=None,
        description="Whose energy use, summed: a list of countries or a country "
        "(region); unset sums the fork's default countries. A bbox counts the "
        "countries it touches.",
    )
    year: int | None = Field(
        default=None,
        ge=1990,
        le=2100,
        description="The balance year; unset takes the latest in the data.",
    )
    by: Literal["sector", "country"] = Field(
        default="sector",
        description="sector: one bar per sector (industry, households, road "
        "transport, ...) stacked by carrier; country: one bar per country, its "
        "whole final use stacked by carrier.",
    )


class IndustryHeatQuery(BaseModel):
    """Whose industrial heat demand to draw, split how."""

    model_config = ConfigDict(extra="forbid")

    window: WindowBox | WindowRegion | WindowCountries | None = Field(
        default=None,
        description="Whose industry, summed: a list of countries or a country "
        "(region); unset sums the fork's default countries. A bbox counts the "
        "countries it touches.",
    )
    by: Literal["sector", "country"] = Field(
        default="sector",
        description="sector: each temperature band stacked by industrial sector "
        "(steel, chemicals, cement, ...); country: each band stacked by country.",
    )


class ConversionGraphQuery(BaseModel):
    """The graph takes no query fields."""

    model_config = ConfigDict(extra="forbid")


class ConversionSankeyQuery(BaseModel):
    """Which colouring the flow diagram opens in; the reader can flip it."""

    model_config = ConfigDict(extra="forbid")

    color_by: Literal["carrier", "sector"] = Field(
        default="carrier",
        description=(
            "Colour the nodes and flows by their carrier, or by their sector "
            "(the record's classification, as the conversion graph draws it)."
        ),
    )


class CostTreemapQuery(BaseModel):
    """The treemap takes no query fields."""

    model_config = ConfigDict(extra="forbid")


class TechnologyCostsQuery(BaseModel):
    """Which technologies the cost comparison sets side by side."""

    model_config = ConfigDict(extra="forbid")

    family: str | None = Field(
        default=None,
        description=(
            "The trade-off to compare (building_heat, district_heat, "
            "hydrogen_supply, firm_power, wind_solar, synthetic_fuels, "
            "industry_steam, industry_firing); default: the family with the "
            "largest capital cost in the network."
        ),
    )
    technologies: list[str] | None = Field(
        default=None,
        description=(
            "technology-data rows to add to the family's own; a row of another "
            "family or priced in another unit is refused."
        ),
    )
    reference: str | None = Field(
        default=None,
        description="The row the others are measured against; default: the family's.",
    )
    n: int = Field(
        default=4, ge=2, le=6, description="How many of the network's rows to show."
    )
    year: int | None = Field(
        default=None,
        ge=2020,
        le=2050,
        description=(
            "The technology-data year; default: the network's planning horizon, "
            "snapped to the tables' five-year steps."
        ),
    )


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
    merge_chains: bool = Field(
        default=True,
        description=(
            "Draw a one-to-one chain inside the network (coal supply -> coal, "
            "a bus and its only load, a refinery that alone drains its fuel, "
            "the distribution grid link and its bus) as one node, named after "
            "its bus carrier or the demand it ends in, so the sankey needs "
            "fewer columns; a source is never folded away. false draws every "
            "step, as a bus_carrier focus always does."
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


class DispatchQuery(BaseModel):
    """Which carrier's operation to draw."""

    model_config = ConfigDict(extra="forbid")

    carrier: str | None = Field(
        default=None,
        description=(
            "The storage or generator carrier to draw; unset picks the one that "
            "supplied the most energy."
        ),
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict the dispatch to a snapshot range."
    )
    period: int | None = Field(
        default=None,
        description="Multi-period networks: the period to draw; unset draws the last.",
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


# What a comparison measures: any statistic, or the emissions the
# `emissions` source reads off the atmosphere bus or the emission factors.
CompareMetric = Metric | Literal["emissions"]
# The sectors a comparison may keep, as `sectors.SECTOR_OPTIONS` names them.
CompareSector = Literal[
    "Power", "Heat", "Transport", "Industry", "Hydrogen", "Fuels", "Carbon", "Other"
]


class CompareQuery(BaseModel):
    """One statistic over several scenarios: what is measured, how each
    scenario's total splits, and how the scenarios are set against each other.

    Every field has a default, so a catalogue plot's query with a few fields
    changed is still a whole query.
    """

    model_config = ConfigDict(extra="forbid")

    metric: CompareMetric = Field(
        default="system_cost",
        description=(
            "The statistic compared: any statistics metric (system_cost, capex, "
            "opex, optimal_capacity, expanded_capacity, energy_balance, supply, "
            "curtailment, prices, capacity_factor, market_value, ...) or "
            "emissions, tonnes of CO2 by source."
        ),
    )
    by: Literal["sector", "carrier", "bus_carrier", "cost_type", "none"] = Field(
        default="sector",
        description=(
            "What each scenario's bar stacks, or what the dots form lists: the "
            "sector (by the record's classification), the carrier, the bus "
            "carrier, capex against opex (system_cost only), or one total."
        ),
    )
    panels: Literal["sector", "bus_carrier"] | None = Field(
        default=None,
        description=(
            "Small multiples, one panel per sector or bus carrier, each with its "
            "own value axis. A flow's panel is its bus carrier's sector."
        ),
    )
    bus_carrier: str | list[str] | None = Field(
        default=None,
        description="Count only these bus carriers (a name, a pattern or a list).",
    )
    carrier: str | list[str] | None = Field(
        default=None, description="Count only these carriers."
    )
    sector: list[CompareSector] | None = Field(
        default=None, description="Keep only these sectors."
    )
    components: list[str] | None = Field(
        default=None,
        description="Count only these component types (Generator, Link, Store, ...).",
    )
    direction: Literal["supply", "withdrawal", "both"] | None = Field(
        default=None,
        description="energy_balance only: supply, withdrawal or both (the default).",
    )
    storage: bool = Field(
        default=False,
        description="Capacity metrics only: count storage energy (MWh), not power.",
    )
    relative: Literal["absolute", "share", "change", "percent_change"] = Field(
        default="absolute",
        description=(
            "absolute values; share of each scenario's own total (stacked); the "
            "change against the reference scenario (delta, dots); or that change "
            "in percent of the reference total."
        ),
    )
    reference: str | None = Field(
        default=None,
        max_length=512,
        description=(
            "The scenario changes are taken against: a network path or display "
            "name of the chart; unset takes the first."
        ),
    )
    fold: int = Field(
        default=8,
        ge=2,
        le=MAX_SERIES - 1,
        description=(
            "Keep the N largest groups (by their size over all scenarios) and sum "
            "the rest as Other; the dots form keeps the N largest and leaves the "
            "rest out."
        ),
    )
    curve: Literal["duration", "monthly"] = Field(
        default="duration",
        description=(
            "lines only: each scenario's values sorted into a duration curve, or "
            "averaged per calendar month."
        ),
    )
    window: SnapshotWindow | None = Field(
        default=None, description="Restrict a time-resolved metric to a snapshot range."
    )
    period: int | None = Field(
        default=None,
        description=(
            "Multi-period networks: compare this investment period; unset "
            "compares each network's last."
        ),
    )


class ColorKey(BaseModel):
    """A dimension and a raw id: what the client resolves colour and name from."""

    dimension: str
    value: str


class CarrierStyle(BaseModel):
    """An id's own `color` and `nice_name`, theme-free: a record carrier's, or a
    category of an input layer (a storage kind)."""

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
    # What the source did that changes nothing a reader sees (float noise, a
    # node it did not draw): the agent's lint reads it, the card does not.
    details: list[str] = Field(default_factory=list)
    carriers: dict[str, CarrierStyle] = Field(default_factory=dict)
    # The networks are planning horizons in rising order: the client colours
    # them on a ramp instead of a palette.
    ordinal: bool | None = None
    encoding: Encoding | None = None
    data: ChartData | None = None


class ChartFormInfo(BaseModel):
    """One form of a source, as the listing endpoint describes it."""

    name: str
    description: str
    max_networks: int
    needs_time: bool
    facets: bool
    needs_networks: bool = True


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
    networks: list[str] = Field(default_factory=list)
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
