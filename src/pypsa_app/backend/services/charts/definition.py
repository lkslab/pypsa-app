"""A chart definition: which source draws which form of what query on which networks.

`FORMS` is the compatibility table, the one place that says which forms a
source draws, how many networks each takes and whether it needs a time axis.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from pypsa_app.backend.schemas.charts import (
    AttributeQuery,
    CapacityMapQuery,
    ChartDefinition,
    CompareQuery,
    ConversionGraphQuery,
    ConversionSankeyQuery,
    CostTreemapQuery,
    DispatchQuery,
    EmissionHistoryQuery,
    EmissionsQuery,
    EnergyBalanceQuery,
    IndustryHeatQuery,
    PlantFleetQuery,
    PriceMapQuery,
    ResourceMapQuery,
    SankeyQuery,
    Source,
    StatisticsChartQuery,
    TechnologyCostsQuery,
)
from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, VALUE
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.vocabulary import MAX_NETWORKS

# The scenarios a comparison draws at most: past a dozen neither a bar per
# scenario nor a colour per scenario reads.
COMPARE_MAX = 12

__all__ = [
    "COMPARE_MAX",
    "FORMS",
    "AttributeForm",
    "FormRule",
    "StatisticsForm",
    "needs_networks",
    "parse_definition",
    "query_model",
]

StatisticsForm = Literal[
    "bar", "stacked_bar", "line", "area", "duration_curve", "heatmap"
]
AttributeForm = Literal["bar", "line", "heatmap"]

_TIME_NEEDED = 'Needs a time-resolved metric with groupby_time="none" or a step.'


@dataclass(frozen=True)
class FormRule:
    """One drawable form: what it is, its network bound and its time need.

    An input form (`needs_networks=False`) reads a run's files and takes no
    network at all.
    """

    description: str
    max_networks: int
    needs_time: bool = False
    facets: bool = False
    needs_networks: bool = True


FORMS: dict[Source, dict[str, FormRule]] = {
    "statistics": {
        "bar": FormRule(
            "Bars: time (or the first groupby column) on x, the next dimension "
            "as series.",
            MAX_NETWORKS,
            facets=True,
        ),
        "stacked_bar": FormRule(
            "Bars with the series stacked; over several networks each network "
            "is one bar and the groupby splits its stack.",
            MAX_NETWORKS,
            facets=True,
        ),
        "line": FormRule("Lines of the statistic.", MAX_NETWORKS, facets=True),
        "area": FormRule("Stacked areas of the statistic.", MAX_NETWORKS, facets=True),
        "duration_curve": FormRule(
            "Each series sorted descending over the share of snapshots "
            f"(0-100 %). {_TIME_NEEDED}",
            MAX_NETWORKS,
            needs_time=True,
            facets=True,
        ),
        "heatmap": FormRule(
            f"Time on x, one row per series value, colour by value. {_TIME_NEEDED}",
            MAX_NETWORKS,
            needs_time=True,
        ),
    },
    "attribute": {
        "bar": FormRule(
            "One bar per component over the whole horizon, top `limit` by "
            "absolute value.",
            1,
        ),
        "line": FormRule("The attribute aggregated over components per step.", 1),
        "heatmap": FormRule("The top `limit` components per step, colour by value.", 1),
    },
    "sankey": {
        "sankey": FormRule(
            "Energy flows of one network: carriers supplying and drawing from "
            "each bus carrier, summed over the window.",
            1,
        )
    },
    "cost_treemap": {
        "cost_treemap": FormRule(
            "System cost of one network: bus carriers outside, carriers inside, "
            "sized by cost.",
            1,
        )
    },
    "capacity_map": {
        "capacity_map": FormRule(
            "Capacity of one network as a pie per bus on a map, sliced by carrier.",
            1,
        )
    },
    "conversion_graph": {
        "conversion_graph": FormRule(
            "What converts into what in one network: bus carriers as hubs, with "
            "the generator, storage and link carriers between them, each sector "
            "in its own region.",
            1,
        )
    },
    "conversion_sankey": {
        "conversion_sankey": FormRule(
            "What converts into what in one network as a sankey: supply into "
            "bus carriers, through the conversions, out to storage and demand, "
            "every flow one width; coloured by carrier or by sector.",
            1,
        )
    },
    "dispatch": {
        "storage": FormRule(
            "One storage carrier's discharging (up) and charging (down) over a "
            "zoomable time axis, its state of charge on a panel below.",
            1,
            needs_time=True,
        ),
        "generator": FormRule(
            "One generator carrier's output over a zoomable time axis against "
            "its capacity line.",
            1,
            needs_time=True,
        ),
    },
    "technology_costs": {
        "bar": FormRule(
            "What technology-data says a few comparable technologies of one "
            "network cost: investment, fixed O&M, running cost, efficiency and "
            "CO2 on site, one panel each, the reference technology first.",
            1,
        )
    },
    "emissions": {
        "emissions": FormRule(
            "Carbon emissions of one network by source: sources as bars largest "
            "first, removals below zero, summed over the window.",
            1,
        )
    },
    "price_map": {
        "price_map": FormRule(
            "Electricity price of one network on a map: a region around each "
            "site filled by its load-weighted mean price.",
            1,
        )
    },
    "resource_map": {
        "map": FormRule(
            "One input layer of a run on a map: CO2 storage sites by kind, salt "
            "caverns shaded by storage per km2, the capacity factor or the land "
            "open to a technology per weather cell, the capacity factor or the "
            "potential of a technology per model region, the existing power plants, "
            "or the base grid; framed on the whole model, a country, a model "
            "region or a bbox, with the detail the frame's scale asks for.",
            0,
            needs_networks=False,
        )
    },
    "plant_fleet": {
        "bar": FormRule(
            "The existing power plants' capacity by fuel, in GW: every unit of "
            "the countries in service by the workflow's own filter, the small "
            "ones and the wind and solar parks included.",
            0,
            needs_networks=False,
        )
    },
    "compare": {
        "stacked": FormRule(
            "One bar per scenario stacked by `by`, negatives below zero, a "
            "diamond at each scenario's net total; relative=share draws 100% bars.",
            COMPARE_MAX,
        ),
        "delta": FormRule(
            "Each scenario's change against the reference, stacked by `by`, with "
            "the net change; over two scenarios a waterfall from one total to the "
            "other.",
            COMPARE_MAX,
        ),
        "dots": FormRule(
            "A dot per scenario on each carrier or bus carrier's row, for a "
            "quantity that does not add up (prices, capacity factors, market "
            "values).",
            COMPARE_MAX,
        ),
        "lines": FormRule(
            "One line per scenario: a duration curve, or a mean per calendar "
            "month, of one time-resolved quantity.",
            COMPARE_MAX,
        ),
        "scorecard": FormRule(
            "Headline indicators by scenario, each cell the value, shaded by its "
            "change against the reference.",
            COMPARE_MAX,
        ),
    },
    "emission_history": {
        "area": FormRule(
            "The greenhouse gas emissions of the countries since 1990, by sector "
            "as stacked areas, LULUCF below zero where it removes, from the EEA "
            "inventory: the history a target is measured against.",
            0,
            needs_networks=False,
        )
    },
    "technology_assumptions": {
        "bar": FormRule(
            "What technology-data says the technologies of one family cost, no "
            "network needed: investment, fixed O&M, running cost, efficiency "
            "and CO2 on site, one panel each, the reference technology first.",
            0,
            needs_networks=False,
        )
    },
    "energy_balance": {
        "bar": FormRule(
            "The final energy use of the countries in one year (Eurostat), in "
            "TWh: one bar per sector or per country, stacked by carrier.",
            0,
            needs_networks=False,
        )
    },
    "industry_heat": {
        "bar": FormRule(
            "Today's industrial process heat of the countries per temperature "
            "band, in TWh a year: one bar per band, stacked by sector or by "
            "country.",
            0,
            needs_networks=False,
        )
    },
}

_QUERY_MODELS: dict[Source, type[BaseModel]] = {
    "statistics": StatisticsChartQuery,
    "attribute": AttributeQuery,
    "sankey": SankeyQuery,
    "cost_treemap": CostTreemapQuery,
    "capacity_map": CapacityMapQuery,
    "conversion_graph": ConversionGraphQuery,
    "conversion_sankey": ConversionSankeyQuery,
    "dispatch": DispatchQuery,
    "emissions": EmissionsQuery,
    "resource_map": ResourceMapQuery,
    "price_map": PriceMapQuery,
    "plant_fleet": PlantFleetQuery,
    "compare": CompareQuery,
    "emission_history": EmissionHistoryQuery,
    "energy_balance": EnergyBalanceQuery,
    "industry_heat": IndustryHeatQuery,
    "technology_costs": TechnologyCostsQuery,
    "technology_assumptions": TechnologyCostsQuery,
}


def needs_networks(source: Source, form: str) -> bool:
    """Whether `(source, form)` draws networks, or a run's files."""
    return FORMS[source][form].needs_networks


def query_model(source: Source) -> type[BaseModel]:
    """The pydantic model validating `source`'s query."""
    return _QUERY_MODELS[source]


def parse_definition(
    source: str,
    form: str | None,
    query: dict[str, Any],
    networks: list[str],
    facet: str | None = None,
) -> ChartDefinition:
    """Validate a chart request into a `ChartDefinition`, else a `ChartRenderError`.

    A missing `form` defaults to the source's own form for the specials and to
    `bar` for statistics and attribute. The returned `query` keeps only the
    fields the caller set.
    """
    if source not in FORMS:
        msg = f"unknown source {source!r}, known sources: {', '.join(FORMS)}"
        raise ChartRenderError(msg)
    known = source
    forms = FORMS[known]
    chosen = form if form is not None else _default_form(known)
    if chosen not in forms:
        msg = (
            f"unknown form {chosen!r} for source {source!r}, "
            f"its forms: {', '.join(forms)}"
        )
        raise ChartRenderError(msg)
    try:
        validated = _QUERY_MODELS[known].model_validate(query)
    except ValidationError as err:
        raise ChartRenderError(_describe(source, err)) from err
    limit = forms[chosen].max_networks
    if not forms[chosen].needs_networks:
        if networks:
            msg = (
                f"source {source!r} draws a run's files, not a network; "
                "leave networks empty and name the run in the query"
            )
            raise ChartRenderError(msg)
    elif not networks:
        msg = f"source {source!r} needs at least one network"
        raise ChartRenderError(msg)
    if len(networks) > limit:
        msg = (
            f"source {source!r} form {chosen!r} draws at most {limit} "
            f"network(s), got {len(networks)}"
        )
        raise ChartRenderError(msg)
    if facet is not None:
        _check_facet(known, chosen, facet)
    return ChartDefinition(
        source=known,
        form=chosen,
        query=validated.model_dump(mode="json", exclude_unset=True),
        networks=[PurePosixPath(p).as_posix() for p in networks],
        facet=facet,
    )


def _check_facet(source: Source, form: str, facet: str) -> None:
    faceting = [name for name, rule in FORMS[source].items() if rule.facets]
    if not faceting:
        msg = f"source {source!r} draws no facets"
        raise ChartRenderError(msg)
    if form not in faceting:
        msg = (
            f"source {source!r} form {form!r} draws no facets; "
            f"facets work on {source}'s forms {faceting}"
        )
        raise ChartRenderError(msg)
    if facet == VALUE:
        msg = f"facet {facet!r} is the measured number, not a dimension to split by"
        raise ChartRenderError(msg)
    if facet in TIME_COLUMNS:
        msg = f"facet {facet!r} is a time column; chart time on x instead"
        raise ChartRenderError(msg)


def _default_form(source: Source) -> str:
    forms = FORMS[source]
    return "bar" if "bar" in forms else next(iter(forms))


def _describe(source: str, err: ValidationError) -> str:
    parts = [
        f"{'.'.join(str(p) for p in e['loc']) or 'query'}: {e['msg']}"
        for e in err.errors()
    ]
    return f"invalid query for source {source!r}: " + "; ".join(parts)
