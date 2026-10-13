"""Chart rows: create, read, list. A chart is a validated, stored chart call."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Chart
from pypsa_app.backend.services.charts.definition import (
    ChartDefinition,
    parse_definition,
)
from pypsa_app.backend.services.charts.render import (
    RenderedChart,
    chart_lint,
    render_chart,
    resolve_records,
)
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.schemas.charts import ChartLint

__all__ = [
    "CreatedChart",
    "create_chart",
    "get_chart",
    "list_charts",
    "render_stored",
]


@dataclass(frozen=True)
class CreatedChart:
    chart: Chart
    lint: ChartLint | None


def _split_form(
    source: str, params: dict[str, Any]
) -> tuple[str | None, dict[str, Any]]:
    """The form and the query inside a stored call's params.

    Statistics carried its form as `kind`, attribute as `chart`; a row written
    here carries `form` for every source.
    """
    query = dict(params)
    form = query.pop("form", None)
    if source == "statistics":
        form = query.pop("kind", form)
    if source == "attribute":
        form = query.pop("chart", form)
        query.pop("over", None)
    return form, query


def _definition(
    source: str, params: dict[str, Any], network_ids: list[str]
) -> ChartDefinition:
    form, query = _split_form(source, params)
    return parse_definition(source, form, query, network_ids)


def create_chart(
    db: Session,
    project: Project,
    *,
    source: str,
    network_ids: list[str],
    params: dict[str, Any],
    user: User | None,
) -> CreatedChart:
    """Validate and store a chart call on the project's networks.

    `network_ids` are record paths in the project's workdir. Refuses an unknown
    source, an invalid query, more networks than the form takes (422), a
    duplicate network (422) and a path that is no record (404). A statistics
    chart renders once through the cache and its result is returned as
    `ChartLint`; a render failure refuses the create with that error's detail.
    """
    definition = _definition(source, params, network_ids)
    resolve_records(project, definition)
    lint = None
    if definition.source == "statistics":
        lint = chart_lint(render_chart(project, definition).spec)

    chart = Chart(
        project_id=project.id,
        recipe=definition.source,
        params={**definition.query, "form": definition.form},
        network_ids=definition.networks,
        meta={"title": default_title(definition)},
        created_by=user.id if user is not None else None,
    )
    db.add(chart)
    db.commit()
    db.refresh(chart)
    return CreatedChart(chart=chart, lint=lint)


def render_stored(chart: Chart) -> RenderedChart:
    """The stored chart's render, 404 naming a network that has left the workdir."""
    return render_chart(
        chart.project, _definition(chart.recipe, chart.params, chart.network_ids)
    )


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
