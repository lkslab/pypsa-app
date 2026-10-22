"""The `statistics` source: any statistics query, drawn as one of six forms."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from pypsa_app.backend.schemas.charts import (
    ChartSpec,
    DurationMarks,
    Encoding,
    StatisticsChartQuery,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.compilers.duration import duration
from pypsa_app.backend.services.charts.compilers.facets import facet_panels
from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, assign_encoding
from pypsa_app.backend.services.charts.spec import ChartRenderError, chart_data
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)
from recordstats.engine import compute_statistics
from recordstats.query import STATIC_METRICS, StatisticsFrame, StatisticsQuery

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pandas as pd
    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.compilers.axes import Drawn

NO_TIME_AXIS = 'needs a time axis: set groupby_time="none" or a step'
# The query's chart knobs: read here, never handed to the engine.
_CHART_KNOBS: Final[set[str]] = {"fold", "marks"}


def compute_encoded(
    params: StatisticsChartQuery,
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    require_time: bool = False,
    facet: str | None = None,
) -> tuple[StatisticsFrame, pd.DataFrame, Encoding, list[str]]:
    """Run the statistics query `params` names and encode its frame.

    `require_time` refuses a frame with no time column before encoding; `facet`
    names the column to split into panels.
    """
    query = StatisticsQuery(
        networks=list(network_ids),
        **params.model_dump(exclude_unset=True, exclude=_CHART_KNOBS),
    )
    result = compute_statistics(query, records)
    if len(result.frame) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(result.frame), MAX_ROWS)
    if require_time and not set(TIME_COLUMNS) & set(result.frame.columns):
        raise ChartRenderError(NO_TIME_AXIS)
    frame, enc, notes = assign_encoding(result, query, facet=facet, fold=params.fold)
    return result, frame, enc, notes


def _draw(
    form: str,
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    order: Sequence[str],
    marks: DurationMarks | None,
) -> Drawn:
    if enc.facet is not None:
        return facet_panels(
            frame,
            enc,
            unit,
            form,
            order=order if enc.facet == "network" else None,
            marks=marks,
        )
    if form in ("bar", "stacked_bar"):
        return bars(frame, enc, unit, stacked=form == "stacked_bar")
    if form in ("line", "area"):
        return lines(frame, enc, unit, area=form == "area")
    if form == "duration_curve":
        return duration(frame, enc, unit, marks=marks)
    return heatmap(frame, enc, unit)


class StatisticsSource:
    """Statistics query, encoded by `assign_encoding`, drawn by one compiler."""

    name: Final = "statistics"
    description = (
        "Any statistic. Dimensions map to axes by one rule: time (or the first "
        "groupby column) on x, the next dimension as series; more than two is "
        "refused."
    )
    query_model = StatisticsChartQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,
    ) -> ChartSpec:
        """Compute the statistic, encode its frame and draw it as `form`."""
        params = cast("StatisticsChartQuery", query)  # parse_definition validated it
        needs_time = FORMS["statistics"][form].needs_time
        if needs_time and params.metric in STATIC_METRICS:
            msg = (
                f"{params.metric} has no time axis; "
                "chart a time-resolved metric instead"
            )
            raise ChartRenderError(msg)
        if params.marks is not None and form != "duration_curve":
            msg = (
                f"marks: the {form} form draws no marks; they are the duration curve's"
            )
            raise ChartRenderError(msg)
        result, frame, enc, notes = compute_encoded(
            params, records, network_ids, require_time=needs_time, facet=facet
        )
        drawn = _draw(form, frame, enc, result.unit, network_ids, params.marks)
        notes = [*notes, *drawn.notes]
        used = {
            str(v)
            for dim in (enc.x, enc.series, enc.facet)
            if dim == "carrier"
            for v in frame[dim].unique()
        }
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=result.unit,
            carriers=carrier_styles(records, used),
            notes=notes,
            encoding=enc,
            data=chart_data(frame),
        )


SOURCE = StatisticsSource()
