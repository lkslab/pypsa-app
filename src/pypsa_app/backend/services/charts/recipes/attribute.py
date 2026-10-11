"""The `attribute` recipe: any component's source, over its members or over time.

Generic over `statistics.sources.resolve_source`'s whole vocabulary rather than a
fixed statistic: a static column, a manifest input attribute or a numeric output
attribute, for any component type the record holds. It is not a statistics
query, so it builds its own frame and `Encoding` and hands them to the shared
bar, line and heatmap compilers.

`over="members"` collapses a time-varying source to one value per member with
`source_aggregation(unit)` (sum for MWh-extensive units, mean otherwise) over
the whole horizon, ranks members by absolute value and keeps the top `limit`.
`over="time"` buckets by the resolved step: `line` aggregates across every
member per step with the same sum/mean rule, `heatmap` keeps the top `limit`
members (by the same horizon-wide ranking) per step.

`_member_time_varying_values` reimplements the sparse-row coalesce over the
whole horizon rather than reusing `time_varying_values`: a NaN-default member
contributes nothing at all instead of poisoning the aggregate, and an
all-uncovered member with a NaN default masks to `None` instead of `0.0`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

import pandas as pd
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.spec import (
    ChartRenderError,
    ChartSpec,
    Encoding,
)
from pypsa_app.backend.services.statistics.sources import (
    ResolvedSource,
    broadcast_values,
    covered_grouped,
    member_rows,
    members,
    resolve_source,
    source_aggregation,
    static_values,
    time_varying_values,
    weight_crumb_threshold,
)
from pypsa_app.backend.services.statistics.support import RESULT_OUTPUTS
from pypsa_app.backend.services.statistics.time import (
    Step,
    Window,
    axis,
    bucketed_axis,
    effective_step,
    horizon,
    horizon_weight,
    steps_metadata,
)
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.kernel.record_views import RecordSQL

MEMBER = "member"
STEP = "step"

_HOUR_THRESHOLD = 72.0
_DAY_THRESHOLD = 24.0 * 90.0

_MEMBER_CHARTS = frozenset({"bar"})
_TIME_CHARTS = frozenset({"line", "heatmap"})


class AttributeParams(BaseModel):
    """`over="members"` allows `bar`, `over="time"` allows `line` and `heatmap`.

    `chart` defaults per `over` when omitted; an explicit value outside the
    allowed set is rejected on the `chart` field itself. `component` and
    `attribute` carry no default, so a missing or blank name fails validation
    instead of reaching `resolve_source`.
    """

    model_config = ConfigDict(extra="forbid")

    component: str = Field(
        min_length=1, description="Component type, e.g. Generator, Link, Bus."
    )
    attribute: str = Field(
        min_length=1,
        description="A numeric attribute of the component: static, input or output.",
    )
    over: Literal["members", "time"] = Field(
        default="members",
        description=(
            "members: one value per component over the whole horizon (bar). "
            "time: per step, aggregated over members (line) or the top "
            "members per step (heatmap)."
        ),
    )
    chart: Literal["line", "bar", "heatmap"] = "bar"
    step: Literal["M", "W", "D", "snapshot"] | None = Field(
        default=None,
        description="Time bucket for over=time; omitted picks one from the horizon.",
    )
    limit: int = Field(
        default=30, ge=1, le=200, description="Top members kept, by absolute value."
    )

    @model_validator(mode="before")
    @classmethod
    def _default_chart_from_over(cls, data: Any) -> Any:
        if isinstance(data, dict) and "chart" not in data:
            over = data.get("over", "members")
            data = {**data, "chart": "bar" if over == "members" else "line"}
        return data

    @field_validator("chart")
    @classmethod
    def _check_chart_matches_over(cls, chart: str, info: ValidationInfo) -> str:
        if "over" not in info.data:
            return chart
        over = info.data["over"]
        allowed = _MEMBER_CHARTS if over == "members" else _TIME_CHARTS
        if chart not in allowed:
            msg = f"chart='{chart}' is incompatible with over='{over}'"
            raise ValueError(msg)
        return chart


def _reduce_over_horizon(
    step_values: list[list[float | str | None]],
    weights: list[float],
    *,
    how: Literal["sum", "mean"],
) -> list[float | None]:
    """One value per column of `step_values`, exact regardless of how coarsely
    the caller bucketed it.

    `sum` is the sum of the buckets' own sums - exact for any bucketing,
    since `time_varying_values`'s `"sum"` rule never divides a bucket by its
    weight. `mean` is the buckets' own weighted mean (`weights`, each
    bucket's summed `generators` weighting from `steps_meta["weight"]`),
    skipping a bucket with no value at all (never treating it as 0) - the
    same formula a `step="snapshot"` bucketing computes one row at a time;
    bucketing coarser only cuts how much `time_varying_values` ever
    has to materialise; it never changes the result.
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


def _member_time_varying_values(
    sql: RecordSQL,
    source: str,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> list[float | None]:
    """One value per member, exact over the WHOLE horizon, at any bucket size.

    Deliberately bypasses `time_varying_values`: its per-bucket coalesce
    (`covered_sum + (weight - covered_weight) * fallback`) fills in a NaN
    fallback for an uncovered snapshot too, which poisons that ENTIRE
    bucket's otherwise-genuine covered sum the moment even one snapshot in
    it is uncovered - wrong the instant a NaN-default source (`mu_upper`,
    `marginal_price`, ...) has just one unassigned snapshot in an otherwise
    fully-covered bucket. `covered_grouped` gives the covered weighted
    sum/weight with no such fill mixed in; summing it across buckets is exact
    for any bucket size (a bucket boundary never changes what a plain SUM
    would report), so bucketing coarse (`"W"`) here is purely a query-size
    knob, never a source of the fallback-poisoning bug above.

    A member's own fallback (its broadcast override, else the source's
    registry default) is folded in once, over the whole horizon, exactly
    the way `time_varying_values` folds it in per bucket - except a NaN
    fallback here contributes nothing at all rather than poisoning
    anything, matching `pandas.sum`/`.mean`'s own `skipna=True` default over
    the member's raw per-snapshot series.
    """
    is_datetime = sql.snapshot_is_timestamp
    step: Step = "W" if is_datetime else "snapshot"
    window = Window(is_datetime=is_datetime, step=step, start=None, end=None)
    view = (
        sql.output(source) if resolved.location == "output" else sql.attribute(source)
    )

    grouped = covered_grouped(sql, view, rows, resolved, window)
    if grouped.empty:
        covered_sum = pd.Series(0.0, index=member_names)
        covered_weight = pd.Series(0.0, index=member_names)
    else:
        totals = grouped.groupby("name")[["weighted_sum", "weight"]].sum()
        totals = totals.reindex(member_names, fill_value=0.0)
        covered_sum = totals["weighted_sum"]
        covered_weight = totals["weight"]

    broadcast = broadcast_values(sql, view, rows, resolved)
    fallback = broadcast.reindex(member_names)
    fallback = fallback.where(fallback.notna(), resolved.default)

    total_weight = horizon_weight(sql)
    uncovered_weight = pd.Series(total_weight, index=member_names).sub(covered_weight)
    # Weights are floats, so a fully-covered member can leave a rounding crumb.
    uncovered_weight = uncovered_weight.where(
        uncovered_weight.abs() > weight_crumb_threshold(total_weight), 0.0
    )
    # A NaN fallback contributes nothing at all, regardless of how many
    # snapshots it would otherwise have covered - never `uncovered * NaN`,
    # which is NaN even when there is nothing uncovered to poison with.
    extra = uncovered_weight.mul(fallback).where(fallback.notna(), 0.0)
    # A member with nothing covered at all and a NaN fallback has genuinely
    # nothing to sum - mask it to `None` rather than let `covered_sum`'s own
    # `fill_value=0.0` read back as a real zero (a `"mean"` source already
    # divides by a zero `covered_weight` into NaN below; `"sum"` never
    # divides at all, so it needs this mask to match).
    total = covered_sum.add(extra).where(fallback.notna() | (covered_weight > 0))

    if source_aggregation(resolved.unit) == "mean":
        # Divide by the full horizon once the fallback is real (an
        # uncovered snapshot counts as that value); by the covered weight
        # alone once it's NaN (skipna - an uncovered snapshot with nothing
        # to fall back to was never really "there" to average in).
        denominator = pd.Series(total_weight, index=member_names).where(
            fallback.notna(), covered_weight
        )
        total = total.div(denominator)
    return [clean_float(v) for v in total]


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


def _static(
    sql: RecordSQL,
    params: AttributeParams,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> list[float | None]:
    return cast(
        "list[float | None]",
        static_values(
            sql, params.component, params.attribute, resolved, member_names, rows
        ),
    )


def _member_frame(
    sql: RecordSQL,
    params: AttributeParams,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> pd.DataFrame:
    if resolved.time_varying:
        raw = _member_time_varying_values(
            sql, params.attribute, resolved, member_names, rows
        )
    else:
        raw = _static(sql, params, resolved, member_names, rows)
    return _ranked_member_frame(member_names, raw, limit=params.limit)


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


def _resolve_step(sql: RecordSQL, step: Step | None, *, is_datetime: bool) -> Step:
    """`step`, else one picked off the horizon: snapshot up to 72 h, D up to 90 d, W."""
    if step is None and is_datetime:
        span = horizon(axis(sql), is_datetime=True)
        hours = 0.0
        if span is not None:
            hours = (
                pd.Timestamp(span["end"]) - pd.Timestamp(span["start"])
            ).total_seconds() / 3600.0
        step = (
            "snapshot"
            if hours <= _HOUR_THRESHOLD
            else "D"
            if hours <= _DAY_THRESHOLD
            else "W"
        )
    return effective_step(step or "snapshot", is_datetime=is_datetime)


def _typed_steps(frame: pd.DataFrame, *, is_datetime: bool) -> pd.DataFrame:
    """`frame` with its step labels as timestamps, or numbers when they are."""
    if is_datetime:
        frame[STEP] = pd.to_datetime(frame[STEP])
    else:
        numeric = pd.to_numeric(frame[STEP], errors="coerce")
        if not numeric.isna().any():
            frame[STEP] = numeric
    return frame


def _time_frame(
    sql: RecordSQL,
    params: AttributeParams,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
    *,
    is_datetime: bool,
) -> pd.DataFrame:
    window = Window(
        is_datetime=is_datetime,
        step=_resolve_step(sql, params.step, is_datetime=is_datetime),
        start=None,
        end=None,
    )
    how = source_aggregation(resolved.unit)
    if resolved.time_varying:
        steps_meta, step_values = time_varying_values(
            sql, params.attribute, resolved, member_names, rows, window
        )
    else:
        steps_meta, _ = steps_metadata(bucketed_axis(sql, window), window)
        raw = _static(sql, params, resolved, member_names, rows)
        step_values = [list(raw) for _ in steps_meta["start"]]

    steps = steps_meta["start"]
    columns = [STEP, MEMBER, "value"] if params.chart == "heatmap" else [STEP, "value"]
    if not steps or not member_names:
        return pd.DataFrame(columns=columns)
    if params.chart == "heatmap":
        frame = _heatmap_frame(
            steps,
            member_names,
            step_values,
            steps_meta["weight"],
            how=how,
            limit=params.limit,
        )
    else:
        frame = _line_frame(steps, step_values, how=how)
    return _typed_steps(frame, is_datetime=is_datetime)


def _attribute_frame(
    sql: RecordSQL, params: AttributeParams
) -> tuple[pd.DataFrame, Encoding, str | None]:
    resolved = resolve_source(sql, params.component, params.attribute)
    if resolved.dtype == "categorical":
        msg = f"categorical attribute '{params.attribute}' cannot be charted"
        raise ChartRenderError(msg)
    if resolved.location == "output" and not (sql.outputs & RESULT_OUTPUTS):
        msg = (
            f"attribute '{params.attribute}' is an optimization result "
            "but the network has none"
        )
        raise ChartRenderError(msg)

    member_names = members(sql, params.component)
    rows = member_rows(sql, params.component, resolved, member_names)
    if params.over == "members":
        frame = _member_frame(sql, params, resolved, member_names, rows)
        return frame, Encoding(x=MEMBER), resolved.unit
    is_datetime = sql.snapshot_is_timestamp
    frame = _time_frame(
        sql, params, resolved, member_names, rows, is_datetime=is_datetime
    )
    series = MEMBER if params.chart == "heatmap" else None
    return frame, Encoding(x=STEP, series=series, time=is_datetime), resolved.unit


class AttributeRecipe:
    """A component attribute over members or time, via the shared compilers."""

    name = "attribute"
    description = (
        "Any numeric attribute of a component type (static, input or output). "
        "over=members: one bar per component over the whole horizon, top "
        "`limit` by absolute value. over=time: a line of the attribute "
        "aggregated over components per step, or a heatmap of the top "
        "`limit` components per step."
    )
    params_model = AttributeParams
    max_networks = 1
    lint = False

    def render(
        self,
        params: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],  # noqa: ARG002
    ) -> ChartSpec:
        """Build the attribute frame from the one record and compile it."""
        params = cast("AttributeParams", params)  # render_recipe validated it
        with record_sql(records[0]) as sql:
            frame, enc, unit = _attribute_frame(sql, params)
        if params.chart == "bar":
            drawn = bars(frame, enc, unit, stacked=False)
        elif params.chart == "line":
            drawn = lines(frame, enc, unit, area=False)
        else:
            drawn = heatmap(frame, enc, unit)
        return ChartSpec(
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            encoding=enc,
        )


RECIPE = AttributeRecipe()
