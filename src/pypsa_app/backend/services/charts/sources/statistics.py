"""The `statistics` source: any statistics query, as a table in one of six forms."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Final

import numpy as np

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    DurationMarks,
    Encoding,
    ReferenceLine,
    StatisticsChart,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.encoding import (
    OTHER,
    TIME_COLUMNS,
    VALUE,
    assign_encoding,
    check_facet_column,
    table_data,
    zero_noise,
)
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import (
    STATIC_METRICS,
    StatisticsFrame,
    StatisticsParams,
    StatisticsQuery,
    compute_statistics,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pandas as pd

    from pypsa_app.backend.services.charts.bind import Bound

NO_TIME_AXIS = 'needs a time axis: set groupby_time="none" or a step'
TOTAL = "total"


def compute_encoded(
    params: StatisticsParams,
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    require_time: bool = False,
    facet: str | None = None,
    fold: int | None = None,
    defined_prices_only: bool = False,
) -> tuple[StatisticsFrame, pd.DataFrame, Encoding, list[str]]:
    """Run the statistics query `params` names and encode its frame.

    `require_time` refuses a frame with no time column before encoding; `facet`
    names the column to split into panels; `fold` folds the smallest
    series into `Other`. Float noise is snapped to 0 and,
    under `drop_zero`, dropped with the exact zeros.
    """
    query = StatisticsQuery(
        networks=list(network_ids), **params.model_dump(exclude_unset=True)
    )
    result = compute_statistics(query, records)
    data = result.frame
    if defined_prices_only:
        data = data[np.isfinite(data[VALUE])]
    snapped = zero_noise(data)
    if query.drop_zero:
        snapped = snapped[snapped[VALUE] != 0].reset_index(drop=True)
    result = dataclasses.replace(result, frame=snapped)
    require_within_row_limit(len(result.frame))
    if require_time and not set(TIME_COLUMNS) & set(result.frame.columns):
        raise UnprocessableError(NO_TIME_AXIS)
    frame, enc, notes = assign_encoding(result, query, facet=facet, fold=fold)
    return result, frame, enc, notes


def _require_sortable_series(frame: pd.DataFrame, enc: Encoding) -> None:
    """A duration curve sorts each series by value, so one with no value at all
    is refused by name.
    """
    groups = (
        [(TOTAL, frame)]
        if enc.series is None
        else [(str(k), part) for k, part in frame.groupby(enc.series, sort=False)]
    )
    for name, part in groups:
        if not part[VALUE].notna().any():
            msg = f"series {name!r} has no values to sort"
            raise UnprocessableError(msg)


def _mark_lines(marks: DurationMarks) -> list[ReferenceLine]:
    """The reference lines a marks knob draws: the mean, then each threshold."""
    return [
        *([ReferenceLine(value="mean")] if marks.mean else []),
        *(ReferenceLine(value=t, share="above") for t in marks.above),
        *(ReferenceLine(value=t, share="below") for t in marks.below),
    ]


class StatisticsSource:
    """Statistics query, encoded by `assign_encoding`, returned as a table."""

    name: Final = "statistics"
    binds: Final = "records"

    def render(self, definition: StatisticsChart, bound: Bound) -> ChartPayload:
        """Compute the statistic, encode its frame and return it as the table."""
        network_ids = list(bound.locals)
        records = list(bound.locals.values())
        params, form, facet = definition.query, definition.form, definition.facet
        fold = definition.fold
        needs_time = StatisticsChart.FORMS[form].needs_time
        if needs_time and params.metric in STATIC_METRICS:
            msg = (
                f"{params.metric} has no time axis; "
                "chart a time-resolved metric instead"
            )
            raise UnprocessableError(msg)
        result, frame, enc, notes = compute_encoded(
            params,
            records,
            network_ids,
            require_time=needs_time,
            facet=facet,
            fold=fold,
            defined_prices_only=form == "duration_curve" and params.metric == "prices",
        )
        if form == "duration_curve":
            _require_sortable_series(frame, enc)
        if definition.marks is not None:
            enc.reference_lines = _mark_lines(definition.marks)
        used = {
            str(v)
            for dim in (enc.x, enc.series, enc.facet)
            if dim == "carrier"
            for v in frame[dim].unique()
            if fold is None or v != OTHER
        }
        return ChartPayload(
            data=table_data(frame, enc),
            unit=result.unit,
            notes=[*notes, *(n for n in result.notes if n not in notes)],
            carriers=carrier_styles(records, used),
        )

    def title(self, definition: StatisticsChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: StatisticsChart, payload: ChartPayload) -> ChartLint:
        """What the payload draws, counted as its kind."""
        return table_lint(payload, definition.facet)

    def check(self, definition: StatisticsChart) -> None:
        """Refuse a facet that is no dimension to split by."""
        check_facet_column(definition.facet)


SOURCE = StatisticsSource()
