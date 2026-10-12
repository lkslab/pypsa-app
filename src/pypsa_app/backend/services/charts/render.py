"""Rendering a stored chart: records from its networks, through the cache."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.services.charts.cache import cached_spec
from pypsa_app.backend.services.charts.registry import render_recipe, validate_params
from pypsa_app.backend.services.networks.store import network_name, optional_network

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.models import Chart
    from pypsa_app.backend.services.charts.spec import ChartSpec

__all__ = ["RenderedChart", "render_cached", "render_chart"]


@dataclass(frozen=True)
class RenderedChart:
    chart: Chart
    spec: ChartSpec
    networks: list[dict[str, Any]]


def render_cached(
    recipe: str,
    params: dict[str, Any],
    records: Sequence[Path],
    network_ids: Sequence[str],
) -> ChartSpec:
    """`render_recipe` through the cache, keyed on the validated params' dump.

    Params are validated before the lookup, so a bad param refuses before any
    cache access.
    """
    canonical = validate_params(recipe, params).model_dump(mode="json")
    return cached_spec(
        recipe,
        canonical,
        records,
        lambda: render_recipe(recipe, params, records, network_ids),
    )


def render_chart(chart: Chart) -> RenderedChart:
    """The chart's spec and its networks' current names.

    404 naming the network when one of the chart's records has left the
    workdir. Names are read after the cache, so a rename never serves a stale
    one.
    """
    records: list[Path] = []
    for path in chart.network_ids:
        record = optional_network(chart.project, path)
        if record is None:
            msg = f"Network {path} of this chart not found"
            raise NotFoundError(msg)
        records.append(record)
    spec = render_cached(chart.recipe, chart.params, records, chart.network_ids)
    return RenderedChart(
        chart=chart,
        spec=spec,
        networks=[
            {"id": path, "name": network_name(record, path)}
            for path, record in zip(chart.network_ids, records, strict=True)
        ],
    )
