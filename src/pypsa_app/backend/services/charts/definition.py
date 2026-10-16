"""A chart definition: which source draws which form of what query on which networks.

`FORMS` is the compatibility table, the one place that says which forms a
source draws, how many networks each takes and whether it needs a time axis.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, VALUE
from pypsa_app.backend.services.charts.sources.attribute import AttributeQuery
from pypsa_app.backend.services.charts.sources.capacity_map import CapacityMapQuery
from pypsa_app.backend.services.charts.sources.conversion_graph import (
    ConversionGraphQuery,
)
from pypsa_app.backend.services.charts.sources.cost_treemap import CostTreemapQuery
from pypsa_app.backend.services.charts.sources.sankey import SankeyQuery
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.vocabulary import MAX_NETWORKS, StatisticsParams

__all__ = [
    "FORMS",
    "AttributeForm",
    "ChartDefinition",
    "FormRule",
    "Source",
    "StatisticsForm",
    "parse_definition",
    "query_model",
]

Source = Literal[
    "statistics",
    "attribute",
    "sankey",
    "cost_treemap",
    "capacity_map",
    "conversion_graph",
]
StatisticsForm = Literal[
    "bar", "stacked_bar", "line", "area", "duration_curve", "heatmap"
]
AttributeForm = Literal["bar", "line", "heatmap"]

_TIME_NEEDED = 'Needs a time-resolved metric with groupby_time="none" or a step.'


@dataclass(frozen=True)
class FormRule:
    """One drawable form: what it is, its network bound and its time need."""

    description: str
    max_networks: int
    needs_time: bool = False
    facets: bool = False


FORMS: dict[Source, dict[str, FormRule]] = {
    "statistics": {
        "bar": FormRule(
            "Bars: time (or the first groupby column) on x, the next dimension "
            "as series.",
            MAX_NETWORKS,
            facets=True,
        ),
        "stacked_bar": FormRule(
            "Bars with the series stacked.", MAX_NETWORKS, facets=True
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
            "the generator, storage and link carriers between them.",
            1,
        )
    },
}

_QUERY_MODELS: dict[Source, type[BaseModel]] = {
    "statistics": StatisticsParams,
    "attribute": AttributeQuery,
    "sankey": SankeyQuery,
    "cost_treemap": CostTreemapQuery,
    "capacity_map": CapacityMapQuery,
    "conversion_graph": ConversionGraphQuery,
}


class ChartDefinition(BaseModel):
    """A chart as data: the source, its form, the source's query and the networks."""

    model_config = ConfigDict(extra="forbid")

    source: Source
    form: str
    query: dict[str, Any]
    networks: list[str]
    facet: str | None = None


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
    if not networks:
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
