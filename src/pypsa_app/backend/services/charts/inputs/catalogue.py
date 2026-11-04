"""The input plot catalogue: the figures of what a run starts from that the
app can always draw, from its dataset store and no run (lkslab/pypsa-app#496).

Each plot is one store-backed `resource_map` layer, or a chart of a store
table (the `plant_fleet` bars beside the plant map, the emission history, the
energy balance, the industrial heat bands, the technology costs), framed on
the countries a study talks
about (or the fork's default countries while none are settled).
A plot that `decides` a field leaves it to the decision model, as a Results
plot does (`catalogue.Plot.decides`): the technology costs' family, which no
store says.
Its role sentence says what the plot answers, for the ranker and the agent;
they are written for scoping, when a reader is choosing what to model. The
slugs start with `i` so a ledger row id names its family on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.files import STORE_LAYERS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.charts import ChartDefinition

__all__ = [
    "INPUT_PLOTS",
    "INPUT_SOURCES",
    "InputPlot",
    "input_definition",
    "input_plot",
]


@dataclass(frozen=True)
class InputPlot:
    """One input plot: its number, slug, name and role, and the store layer
    (and technology) it draws; `source` and `form` name the chart when it is
    not the map of that layer, `options` the query fields it fixes, `store`
    the dataset of a chart that draws no layer, and `decides` the query
    fields the decision model may set."""

    number: int
    slug: str
    name: str
    role: str
    layer: str
    tech: str | None = None
    source: str = "resource_map"
    form: str = "map"
    options: dict[str, Any] = field(default_factory=dict)
    store: str | None = None
    decides: tuple[str, ...] = ()

    @property
    def dataset(self) -> str:
        return self.store or STORE_LAYERS[self.layer]


INPUT_PLOTS: Final = (
    InputPlot(
        1,
        "i01-built-up-areas",
        "Built-up land",
        "Where towns, cities, industry and transport routes lie, the land the "
        "model keeps wind turbines a distance from, in CORINE's own classes.",
        "built_up",
    ),
    InputPlot(
        2,
        "i02-wind-capacity-factor-cells",
        "Onshore wind resource per weather cell",
        "Where the wind blows across the countries under discussion, cell by "
        "cell, before any land is excluded.",
        "cell_capacity_factor",
        "onwind",
    ),
    InputPlot(
        3,
        "i03-solar-capacity-factor-cells",
        "Solar resource per weather cell",
        "How strong the sun is across the countries under discussion, cell by "
        "cell, before any land is excluded.",
        "cell_capacity_factor",
        "solar",
    ),
    InputPlot(
        4,
        "i04-offshore-capacity-factor-cells",
        "Offshore wind resource per weather cell",
        "How strong the wind is off the coasts under discussion, cell by cell, "
        "for bottom-fixed turbines.",
        "cell_capacity_factor",
        "offwind",
    ),
    InputPlot(
        5,
        "i05-existing-power-plants",
        "Existing power plants",
        "Which power plants stand today in the countries under discussion, by "
        "fuel and size: the fleet the model starts from.",
        "existing_plants",
    ),
    InputPlot(
        6,
        "i06-transmission-grid",
        "The transmission grid today",
        "Which high-voltage lines, DC links and substations connect the "
        "countries under discussion today.",
        "existing_grid",
    ),
    InputPlot(
        7,
        "i07-capacity-by-fuel",
        "Existing capacity by fuel",
        "How much capacity of each fuel the countries under discussion have "
        "today, the small units and the wind and solar parks included: the "
        "fleet the model starts from, in numbers.",
        "existing_plants",
        source="plant_fleet",
        form="bar",
    ),
    InputPlot(
        8,
        "i08-population-by-region",
        "Population by region",
        "Where people live in the countries under discussion, region by "
        "region: the weights the model splits each country's demand by.",
        "population",
    ),
    InputPlot(
        9,
        "i09-land-cover-onshore-wind",
        "Land cover open to onshore wind",
        "What covers the land in the countries under discussion and which of it "
        "the model lets onshore wind use: farmland, forest and grass yes; towns "
        "and a 1 km ring around them, wetlands and water no.",
        "land_cover",
        "onwind",
    ),
    InputPlot(
        10,
        "i10-land-cover-solar",
        "Land cover open to solar",
        "What covers the land in the countries under discussion and which of it "
        "the model lets solar use: farmland, grassland and built-up land yes; "
        "forest, shrub, wetlands and water no.",
        "land_cover",
        "solar",
    ),
    InputPlot(
        11,
        "i11-industrial-sites",
        "Industrial sites and their emissions",
        "Where the steelworks, cement kilns, refineries, chemical plants and the "
        "rest of industry stand in the countries under discussion, sized by "
        "their CO2: the demand the model's industry sector spreads over its "
        "regions, and the point sources carbon capture would serve.",
        "industry_sites",
    ),
    InputPlot(
        12,
        "i12-district-heating-areas",
        "District heating areas",
        "Where the towns and cities of the countries under discussion have "
        "heat networks today, shaded by how much heat they deliver: the areas "
        "the model's urban central heat, its large heat pumps, waste heat and "
        "geothermal heat can serve.",
        "dh_areas",
    ),
    InputPlot(
        13,
        "i13-geothermal-temperature",
        "Rock temperature at depth",
        "How hot the rock is below the countries under discussion: at 3 km, "
        "where it passes 70 °C hydrothermal wells can feed heat networks; at "
        "5 km, where it reaches 150 °C enhanced geothermal can supply power and "
        "industrial process heat; the hot basins (the Upper Rhine, the Molasse, "
        "Pannonia, Tuscany) are where the model finds cheap geothermal heat and "
        "power.",
        "geothermal_temperature",
        options={"depth_km": 3},
    ),
    InputPlot(
        14,
        "i14-emission-history",
        "Greenhouse gas emissions since 1990",
        "How much the countries under discussion emitted each year since 1990 "
        "and in which sectors: the history an emission target is measured "
        "against, and the cuts already made.",
        "emission_history",
        source="emission_history",
        form="area",
    ),
    InputPlot(
        15,
        "i15-final-energy-use",
        "Final energy use by sector and carrier",
        "How much energy the countries under discussion use today, sector by "
        "sector, and how much of it is electricity, gas, oil or heat: the "
        "demand the model starts from and the share it must switch.",
        "energy_balance",
        source="energy_balance",
        form="bar",
    ),
    InputPlot(
        16,
        "i16-technology-costs",
        "Technology costs",
        "What technology-data says the technologies of one trade-off cost to "
        "build and run, how efficient they are and what they emit on site: the "
        "cost assumptions the model will choose between, an incumbent against "
        "its alternatives.",
        "",
        source="technology_assumptions",
        form="bar",
        store="costs",
        decides=("family",),
    ),
    InputPlot(
        17,
        "i17-industry-heat-by-temperature-band",
        "Industrial heat demand by temperature band",
        "How much process heat the industry of the countries under discussion "
        "needs below 100, at 100-200, 200-500 and above 500 °C at today's "
        "production, sector by sector: the demand each band's heat pumps, "
        "boilers, biomass, gas or hydrogen compete to serve.",
        "industry_heat",
        source="industry_heat",
        form="bar",
    ),
)
# The chart sources the input plots draw with.
INPUT_SOURCES: Final = frozenset(p.source for p in INPUT_PLOTS)


def input_plot(slug: str) -> InputPlot | None:
    """The input plot with `slug`, or None."""
    return next((p for p in INPUT_PLOTS if p.slug == slug), None)


def input_definition(
    plot: InputPlot, countries: Sequence[str] | None, cutout: str | None
) -> ChartDefinition:
    """The plot's chart, framed on `countries` (None: the fork's default
    countries) and, for a weather-cell plot, read from `cutout`."""
    window = {"countries": [c.upper() for c in countries]} if countries else None
    if plot.store is not None:
        return parse_definition(plot.source, plot.form, dict(plot.options), [])
    if plot.source != "resource_map":
        query = {**plot.options, **({"window": window} if window else {})}
        return parse_definition(plot.source, plot.form, query, [])
    query: dict[str, Any] = {"layer": plot.layer, **plot.options}
    if plot.tech is not None:
        query["tech"] = plot.tech
    if window:
        query["window"] = window
    if cutout and plot.layer == "cell_capacity_factor":
        query["cutout"] = cutout
    return parse_definition("resource_map", "map", query, [])
