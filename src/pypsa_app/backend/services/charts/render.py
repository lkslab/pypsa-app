"""Rendering a stored chart: records from its networks, through the cache."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Network
from pypsa_app.backend.services.charts.cache import cached_spec
from pypsa_app.backend.services.charts.registry import render_recipe, validate_params
from pypsa_app.backend.services.networks.queries import readable_record_path

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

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


def render_chart(db: Session, chart: Chart) -> RenderedChart:
    """The chart's spec and its networks' current names.

    404 naming the network when one of the chart's networks is gone or its
    record has left the disk. Names are read after the cache, so a rename
    never serves a stale one.
    """
    rows: list[Network] = []
    for raw in chart.network_ids:
        network = _load(db, chart, raw)
        if network is None or network.record_missing:
            msg = f"Network {raw} of this chart not found"
            raise NotFoundError(msg)
        rows.append(network)
    records = [readable_record_path(n) for n in rows]
    spec = render_cached(chart.recipe, chart.params, records, chart.network_ids)
    names = {
        n.id: n.name
        for n in db.scalars(select(Network).where(Network.id.in_([r.id for r in rows])))
    }
    return RenderedChart(
        chart=chart,
        spec=spec,
        networks=[{"id": n.id, "name": names[n.id]} for n in rows],
    )


def _load(db: Session, chart: Chart, raw: str) -> Network | None:
    try:
        network = db.get(Network, uuid.UUID(raw))
    except ValueError:
        return None
    if network is None or network.project_id != chart.project_id:
        return None
    return network
