"""Chart rows: create, read, list. A chart is a validated, stored recipe call."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Chart
from pypsa_app.backend.schemas.charts import ChartLint
from pypsa_app.backend.services.charts.registry import (
    check_network_count,
    get_recipe,
    validate_params,
)
from pypsa_app.backend.services.charts.render import render_cached
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.services.networks.store import require_network

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.services.charts.spec import ChartSpec

__all__ = ["CreatedChart", "create_chart", "get_chart", "list_charts"]


@dataclass(frozen=True)
class CreatedChart:
    chart: Chart
    lint: ChartLint | None


def _lint(spec: ChartSpec) -> ChartLint:
    series = spec.option.get("series", [])
    points = sum(len(s.get("data", [])) for s in series)
    enc = spec.encoding
    return ChartLint(
        x=enc.x if enc else None,
        series=enc.series if enc else None,
        series_count=len(series),
        points=points,
        unit=spec.unit,
        notes=list(spec.notes),
    )


def create_chart(
    db: Session,
    project: Project,
    *,
    recipe: str,
    network_ids: list[str],
    params: dict[str, Any],
    user: User | None,
) -> CreatedChart:
    """Validate and store a recipe call on the project's networks.

    `network_ids` are record paths in the project's workdir. Refuses an unknown
    recipe, invalid params, more networks than the recipe's `max_networks`
    (422), a duplicate network (422), and a path that is no record (404). A
    `lint` recipe renders once through the cache and its result is returned as
    `ChartLint`; a render failure refuses the create with that error's detail.
    Other recipes store without rendering.
    """
    chosen = get_recipe(recipe)
    validated = validate_params(recipe, params)
    stored = validated.model_dump(mode="json", exclude_unset=True)

    check_network_count(chosen, network_ids)
    canonical = [PurePosixPath(path).as_posix() for path in network_ids]
    records = [require_network(project, path) for path in canonical]
    if len(set(records)) != len(records):
        dup = next(
            path
            for path, record in zip(canonical, records, strict=True)
            if records.count(record) > 1
        )
        msg = f"duplicate network {dup} in the chart's networks"
        raise ChartRenderError(msg)
    lint: ChartLint | None = None
    if chosen.lint:
        spec = render_cached(recipe, stored, records, canonical)
        lint = _lint(spec)

    chart = Chart(
        project_id=project.id,
        recipe=recipe,
        params=stored,
        network_ids=canonical,
        meta={"title": default_title(recipe, stored)},
        created_by=user.id if user is not None else None,
    )
    db.add(chart)
    db.commit()
    db.refresh(chart)
    return CreatedChart(chart=chart, lint=lint)


def get_chart(db: Session, chart_id: uuid.UUID) -> Chart:
    """The chart row, or 404."""
    chart = db.get(Chart, chart_id)
    if chart is None:
        msg = "Chart not found"
        raise NotFoundError(msg)
    return chart


def list_charts(db: Session, project_id: uuid.UUID) -> list[Chart]:
    """The project's charts, newest first."""
    return list(
        db.scalars(
            select(Chart)
            .where(Chart.project_id == project_id)
            .order_by(Chart.created_at.desc())
        )
    )


def charts_by_id(db: Session, chart_ids: Iterable[str]) -> dict[str, Chart]:
    """The charts among `chart_ids`, keyed by hex32; unknown ids are skipped."""
    ids: dict[uuid.UUID, str] = {}
    for raw in chart_ids:
        try:
            ids[uuid.UUID(raw)] = uuid.UUID(raw).hex
        except ValueError:
            continue
    if not ids:
        return {}
    rows = db.scalars(select(Chart).where(Chart.id.in_(list(ids))))
    return {c.id.hex: c for c in rows}
