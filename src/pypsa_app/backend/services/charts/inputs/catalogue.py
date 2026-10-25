"""The input plot catalogue: the maps of what a run starts from that the app
can always draw, from its dataset store and no run (lkslab/pypsa-app#496).

Each plot is one store-backed `resource_map` layer, framed on the countries a
study talks about (or the fork's default countries while none are settled).
Its role sentence says what the plot answers, for the ranker and the agent;
they are written for scoping, when a reader is choosing what to model. The
slugs start with `i` so a ledger row id names its family on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.files import STORE_LAYERS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.charts import ChartDefinition

__all__ = ["INPUT_PLOTS", "InputPlot", "input_definition", "input_plot"]


@dataclass(frozen=True)
class InputPlot:
    """One input plot: its number, slug, name and role, and the layer (and
    technology) it draws."""

    number: int
    slug: str
    name: str
    role: str
    layer: str
    tech: str | None = None
    panels: tuple[str, ...] = ()

    @property
    def dataset(self) -> str:
        return STORE_LAYERS[self.layer]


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
        "Existing power plants and capacity by fuel",
        "Which power plants stand today in the countries under discussion, by "
        "fuel and size, and how much of each fuel there is: the fleet the "
        "model starts from.",
        "existing_plants",
        panels=("fleet",),
    ),
    InputPlot(
        6,
        "i06-transmission-grid",
        "The transmission grid today",
        "Which high-voltage lines, DC links and substations connect the "
        "countries under discussion today.",
        "existing_grid",
    ),
)


def input_plot(slug: str) -> InputPlot | None:
    """The input plot with `slug`, or None."""
    return next((p for p in INPUT_PLOTS if p.slug == slug), None)


def input_definition(
    plot: InputPlot, countries: Sequence[str] | None, cutout: str | None
) -> ChartDefinition:
    """The plot's chart, framed on `countries` (None: the fork's default
    countries) and, for a weather-cell plot, read from `cutout`."""
    query: dict[str, Any] = {"layer": plot.layer}
    if plot.tech is not None:
        query["tech"] = plot.tech
    if plot.panels:
        query["panels"] = list(plot.panels)
    if countries:
        query["window"] = {"countries": [c.upper() for c in countries]}
    if cutout and plot.layer == "cell_capacity_factor":
        query["cutout"] = cutout
    return parse_definition("resource_map", "map", query, [])
