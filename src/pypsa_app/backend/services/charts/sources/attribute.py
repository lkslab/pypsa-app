"""The `attribute` source: any component attribute, over its members or over time."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, Literal

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    AttributeChart,
    AttributeQuery,
    ChartLint,
    ChartPayload,
    Encoding,
)
from pypsa_app.backend.services.charts.encoding import table_data, zero_noise
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.utils.serializers import clean_float
from recordstats import Step, open_record

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pypsa_app.backend.services.charts.bind import Bound
    from recordstats import RecordReader

MEMBER = "member"
STEP = "step"

_HOUR_THRESHOLD = 72.0
_DAY_THRESHOLD = 24.0 * 90.0


def _reduce_over_horizon(
    step_values: list[list[float | str | None]],
    weights: list[float],
    *,
    how: Literal["sum", "mean"],
) -> list[float | None]:
    """One value per column of `step_values`, exact at any bucketing: sum of sums,
    or the weighted mean of covered buckets.
    """
    if not step_values:
        return []
    frame = pd.DataFrame(step_values, dtype="float64")
    if how == "sum":
        return [clean_float(v) for v in frame.sum(skipna=True, min_count=1)]

    weight = pd.Series(weights, index=frame.index, dtype="float64")
    covered_weight = frame.notna().mul(weight, axis=0).sum()
    weighted_sum = frame.mul(weight, axis=0).sum(skipna=True, min_count=1)
    return [clean_float(v) for v in weighted_sum / covered_weight]


def _top_members(series: pd.Series, limit: int) -> pd.Series:
    """`series` reordered by absolute value (descending, NaN last), top `limit` kept."""
    order = series.abs().sort_values(ascending=False, na_position="last").index
    return series.reindex(order).head(limit)


def _ranked_member_frame(
    member_names: list[str], values: list[float | None], *, limit: int
) -> pd.DataFrame:
    """`[member, value]`, ranked by absolute value, top `limit` kept."""
    series = pd.Series(values, index=member_names, dtype="float64")
    top = _top_members(series, limit)
    return pd.DataFrame({MEMBER: list(top.index), "value": top.to_numpy()})


def _member_frame(reader: RecordReader, params: AttributeQuery) -> pd.DataFrame:
    members = reader.members(params.component)
    totals = reader.attribute_totals(params.component, params.attribute)
    return _ranked_member_frame(members, totals, limit=params.limit)


def _line_frame(
    steps: list[str],
    step_values: list[list[float | str | None]],
    *,
    how: Literal["sum", "mean"],
) -> pd.DataFrame:
    """`[step, value]`, every member aggregated together per step."""
    values: list[float | None] = []
    for row in step_values:
        series = pd.Series(row, dtype="float64")
        aggregated = (
            series.sum(skipna=True, min_count=1)
            if how == "sum"
            else series.mean(skipna=True)
        )
        values.append(clean_float(aggregated))
    return pd.DataFrame({STEP: steps, "value": values})


def _heatmap_frame(
    steps: list[str],
    member_names: list[str],
    step_values: list[list[float | str | None]],
    weights: list[float],
    *,
    how: Literal["sum", "mean"],
    limit: int,
) -> pd.DataFrame:
    """`[step, member, value]`, top `limit` members by absolute aggregate."""
    aggregate = _reduce_over_horizon(step_values, weights, how=how)
    ranking = pd.Series(aggregate, index=member_names, dtype="float64")
    kept = list(_top_members(ranking, limit).index)
    column_of = {name: i for i, name in enumerate(member_names)}
    records = [
        {STEP: step, MEMBER: member, "value": clean_float(row[column_of[member]])}
        for step, row in zip(steps, step_values, strict=True)
        for member in kept
    ]
    return pd.DataFrame(records, columns=[STEP, MEMBER, "value"])


def _resolve_step(reader: RecordReader, step: Step | None) -> Step:
    """`step`, else `"snapshot"` up to 72 h, `"D"` up to 90 d and `"W"` beyond.

    A non-timestamp axis defaults to `"snapshot"`.
    """
    if step is not None:
        return step
    if not reader.snapshot_is_timestamp:
        return "snapshot"
    span = reader.horizon()
    hours = 0.0
    if span is not None:
        hours = (
            pd.Timestamp(span["end"]) - pd.Timestamp(span["start"])
        ).total_seconds() / 3600.0
    if hours <= _HOUR_THRESHOLD:
        return "snapshot"
    return "D" if hours <= _DAY_THRESHOLD else "W"


def _step_typing(
    steps: Sequence[Any], *, is_datetime: bool
) -> Callable[[pd.Series], pd.Series]:
    """The conversion of step labels to timestamps, or to numbers when every
    step of the full order is one, decided once so a frame and the order it
    is drawn against can never disagree on the type.
    """

    def to_datetime(column: pd.Series) -> pd.Series:
        return pd.Series(pd.to_datetime(column), index=column.index)

    def to_numeric(column: pd.Series) -> pd.Series:
        return pd.Series(pd.to_numeric(column), index=column.index)

    if is_datetime:
        return to_datetime
    if not pd.to_numeric(pd.Series(list(steps)), errors="coerce").isna().any():
        return to_numeric
    return lambda column: column


def _time_frame(
    reader: RecordReader,
    params: AttributeQuery,
    form: str,
    *,
    is_datetime: bool,
) -> pd.DataFrame:
    """`[step, value]` per step, or `[step, member, value]` for the heatmap.

    The step column is typed against the full step order, since the frame may
    miss steps.
    """
    step = _resolve_step(reader, params.step)
    read = reader.attribute_values(params.component, params.attribute, step=step)
    resolved = read.resolved
    member_names = read.members
    how = resolved.aggregation
    if how is None:
        msg = f"numeric attribute '{params.attribute}' resolved without an aggregation"
        raise RuntimeError(msg)
    if read.steps is None:
        spread = reader.steps(step)
        steps_meta = spread
        step_values = [list(read.values[0]) for _ in spread.start]  # noqa: PD011
    else:
        steps_meta = read.steps
        step_values = read.values  # noqa: PD011

    steps = steps_meta.start
    columns = [STEP, MEMBER, "value"] if form == "heatmap" else [STEP, "value"]
    if not steps or not member_names:
        return pd.DataFrame(columns=columns)
    if form == "heatmap":
        frame = _heatmap_frame(
            steps,
            member_names,
            step_values,
            steps_meta.weight,
            how=how,
            limit=params.limit,
        )
    else:
        frame = _line_frame(steps, step_values, how=how)
    frame[STEP] = _step_typing(steps, is_datetime=is_datetime)(frame[STEP])
    return frame


def _attribute_frame(
    reader: RecordReader, params: AttributeQuery, form: str
) -> tuple[pd.DataFrame, Encoding, str | None]:
    """The frame, its encoding and its unit."""
    resolved = reader.resolve_attribute(params.component, params.attribute)
    if resolved.dtype == "categorical":
        msg = f"categorical attribute '{params.attribute}' cannot be charted"
        raise UnprocessableError(msg)
    if resolved.location == "output" and not reader.has_results:
        msg = (
            f"attribute '{params.attribute}' is an optimization result "
            "but the network has none"
        )
        raise UnprocessableError(msg)

    if form == "bar":
        frame = _member_frame(reader, params)
        return frame, Encoding(x=MEMBER), resolved.unit
    is_datetime = reader.snapshot_is_timestamp
    frame = _time_frame(reader, params, form, is_datetime=is_datetime)
    series = MEMBER if form == "heatmap" else None
    frame = zero_noise(frame)
    enc = Encoding(x=STEP, series=series, time=is_datetime)
    return frame, enc, resolved.unit


class AttributeSource:
    """A component attribute over members or time, as a table."""

    name: Final = "attribute"
    binds: Final = "records"

    def render(self, definition: AttributeChart, bound: Bound) -> ChartPayload:
        """Build the attribute frame from the one record and return it as the table."""
        records = list(bound.locals.values())
        params, form = definition.query, definition.form
        with open_record(records[0]) as reader:
            frame, enc, unit = _attribute_frame(reader, params, form)
        return ChartPayload(data=table_data(frame, enc), unit=unit)

    def title(self, definition: AttributeChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: AttributeChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """What the payload draws, counted as its kind."""
        return table_lint(payload)

    def check(self, definition: AttributeChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = AttributeSource()
