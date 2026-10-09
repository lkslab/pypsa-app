"""The `attribute` plot kind: any component's source, over its members or over time.

Generic over `statistics.sources.resolve_source`'s whole vocabulary rather than a
fixed statistic - a static column, a manifest input attribute or a numeric
output attribute, for any component type the record holds (no `MAP_COMPONENTS`
gate; that restriction is the map lens' own, not this kind's).

`over="member"` collapses a time-varying source to one value per member with
`source_aggregation(unit)` (sum for MWh-extensive units, mean otherwise) over
the whole horizon, ranks members by absolute value and keeps the top `limit`.
`over="time"` buckets by the resolved step: `line`/`area` aggregate across
every member per step with the same sum/mean rule, `heatmap` keeps the top
`limit` members (by the same horizon-wide ranking) per step. `over="time"`'s
sparse-row coalesce (a member's own broadcast value, else the source's
default, filling in for snapshots a per-snapshot row doesn't cover) reuses
`statistics.sources.time_varying_values` unchanged, only reducing its per-step,
per-member output further. `over="member"`'s own `_member_time_varying_values`
below reimplements that coalesce over the whole horizon, with one deliberate
divergence: a NaN-default member contributes nothing at all rather than
poisoning the aggregate, and an all-uncovered member with a NaN default masks
to `None` instead of a spurious `0.0` - see its own docstring for why it
bypasses `time_varying_values` rather than reusing it.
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

from pypsa_app.backend.services.plots.base import (
    ChartType,
    FrameDefaults,
    PlotKind,
    PlotParameterError,
    PlotStep,
    ResultsRequiredError,
    resolve_step,
)
from pypsa_app.backend.services.plots.options import (
    categorical_bar,
    heatmap,
    time_series,
)
from pypsa_app.backend.services.statistics.metrics import RESULT_OUTPUTS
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
from pypsa_app.backend.services.statistics.time import (
    Step,
    Window,
    bucketed_axis,
    horizon_weight,
    steps_metadata,
)
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = ["AttributeKind"]

_MEMBER_COLUMNS = ["member", "value"]
_TIME_COLUMNS = ["step", "value"]
_HEATMAP_COLUMNS = ["step", "member", "value"]

_MEMBER_CHARTS = frozenset({"bar", "horizontal_bar"})
_TIME_CHARTS = frozenset({"line", "area", "heatmap"})


class AttributeParams(BaseModel):
    """`over="member"` allows `bar`/`horizontal_bar`, `over="time"` allows
    `line`/`area`/`heatmap`.

    `chart` defaults per `over` when the caller omits it: an explicit value
    outside the allowed set for `over` is rejected, scoped to the `chart`
    field itself so the 422 detail names it. `component`/`source` carry no
    default at all (`min_length=1` rejects an explicitly empty string too),
    so a missing or blank name 422s through the model itself - never a 404
    from `resolve_source` on a name the client never actually chose. That
    means `params_model()` (discovery's own no-argument probe, `service.py`)
    cannot construct this model; `service._discovery_probe` falls back to
    `model_construct()` for it, and `frame_defaults` below is the one place
    that must tolerate reading a field a construct like that leaves unset.
    """

    model_config = ConfigDict(extra="forbid")

    component: str = Field(min_length=1, json_schema_extra={"role": "component"})
    source: str = Field(min_length=1, json_schema_extra={"role": "source"})
    over: Literal["member", "time"] = "member"
    step: PlotStep | None = Field(default=None, json_schema_extra={"role": "step"})
    limit: int = Field(default=30, ge=1, le=200)
    chart: Literal["bar", "horizontal_bar", "line", "area", "heatmap"] = Field(
        default="horizontal_bar", json_schema_extra={"role": "chart"}
    )

    @model_validator(mode="before")
    @classmethod
    def _default_chart_from_over(cls, data: Any) -> Any:
        if isinstance(data, dict) and "chart" not in data:
            over = data.get("over", "member")
            data = {**data, "chart": "horizontal_bar" if over == "member" else "line"}
        return data

    @field_validator("chart")
    @classmethod
    def _check_chart_matches_over(cls, chart: str, info: ValidationInfo) -> str:
        if "over" not in info.data:
            # `over` itself failed validation - skip the cross-check rather
            # than judge `chart` against a guessed default and pile a
            # spurious second error onto the real one.
            return chart
        over = info.data["over"]
        allowed = _MEMBER_CHARTS if over == "member" else _TIME_CHARTS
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
    """`["member", "value"]`, ranked by absolute value, top `limit` kept."""
    if not member_names:
        return pd.DataFrame(columns=_MEMBER_COLUMNS)
    series = pd.Series(values, index=member_names, dtype="float64")
    top = _top_members(series, limit)
    return pd.DataFrame({"member": list(top.index), "value": top.to_numpy()})


def _member_frame(
    sql: RecordSQL,
    params: AttributeParams,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> pd.DataFrame:
    if not resolved.time_varying:
        raw = cast(
            "list[float | None]",
            static_values(
                sql, params.component, params.source, resolved, member_names, rows
            ),
        )
    else:
        raw = _member_time_varying_values(
            sql, params.source, resolved, member_names, rows
        )
    return _ranked_member_frame(member_names, raw, limit=params.limit)


def _line_frame(
    steps: list[str],
    step_values: list[list[float | str | None]],
    *,
    how: Literal["sum", "mean"],
) -> pd.DataFrame:
    """`["step", "value"]`, every member aggregated together per step."""
    values: list[float | None] = []
    for row in step_values:
        series = pd.Series(row, dtype="float64")
        aggregated = (
            series.sum(skipna=True, min_count=1)
            if how == "sum"
            else series.mean(skipna=True)
        )
        values.append(clean_float(aggregated))
    return pd.DataFrame({"step": steps, "value": values})


def _heatmap_frame(
    steps: list[str],
    member_names: list[str],
    step_values: list[list[float | str | None]],
    weights: list[float],
    *,
    how: Literal["sum", "mean"],
    limit: int,
) -> pd.DataFrame:
    """`["step", "member", "value"]`, top `limit` members by absolute aggregate."""
    aggregate = _reduce_over_horizon(step_values, weights, how=how)
    ranking = pd.Series(aggregate, index=member_names, dtype="float64")
    kept = list(_top_members(ranking, limit).index)
    column_of = {name: i for i, name in enumerate(member_names)}
    records = [
        {"step": step, "member": member, "value": clean_float(row[column_of[member]])}
        for step, row in zip(steps, step_values, strict=True)
        for member in kept
    ]
    return pd.DataFrame(records, columns=_HEATMAP_COLUMNS)


def _time_frame(
    sql: RecordSQL,
    params: AttributeParams,
    resolved: ResolvedSource,
    member_names: list[str],
    rows: list[dict[str, object]],
) -> pd.DataFrame:
    is_datetime = sql.snapshot_is_timestamp
    effective_step = resolve_step(sql, params.step, is_datetime=is_datetime)
    window = Window(is_datetime=is_datetime, step=effective_step, start=None, end=None)
    how = source_aggregation(resolved.unit)

    if resolved.time_varying:
        steps_meta, step_values = time_varying_values(
            sql, params.source, resolved, member_names, rows, window
        )
    else:
        bucketed = bucketed_axis(sql, window)
        steps_meta, _label_of = steps_metadata(bucketed, window)
        raw = cast(
            "list[float | None]",
            static_values(
                sql, params.component, params.source, resolved, member_names, rows
            ),
        )
        step_values = [list(raw) for _ in steps_meta["start"]]

    steps = steps_meta["start"]
    columns = _HEATMAP_COLUMNS if params.chart == "heatmap" else _TIME_COLUMNS
    if not steps or not member_names:
        frame = pd.DataFrame(columns=columns)
        frame.attrs["datetime_axis"] = is_datetime
        return frame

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
    frame.attrs["datetime_axis"] = is_datetime
    return frame


def _attribute_frame(sql: RecordSQL, params: AttributeParams) -> pd.DataFrame:
    resolved = resolve_source(sql, params.component, params.source)
    if resolved.dtype == "categorical":
        msg = f"categorical source '{params.source}' cannot be plotted"
        raise PlotParameterError(msg)
    if resolved.location == "output" and not (sql.outputs & RESULT_OUTPUTS):
        raise ResultsRequiredError

    member_names = members(sql, params.component)
    rows = member_rows(sql, params.component, resolved, member_names)

    if params.over == "member":
        frame = _member_frame(sql, params, resolved, member_names, rows)
    else:
        frame = _time_frame(sql, params, resolved, member_names, rows)
    frame.attrs["unit"] = resolved.unit
    return frame


def _heatmap_option(frame: pd.DataFrame, *, unit: str | None) -> dict[str, Any]:
    if frame.empty:
        return heatmap([], [], [], unit=unit)
    steps = list(dict.fromkeys(frame["step"]))
    member_names = list(dict.fromkeys(frame["member"]))
    # `pd.DataFrame(records)` upcasts a column mixing `None` with floats to
    # `float64`, turning every `None` cell back into NaN - re-clean here so a
    # genuinely missing cell reads as `None` (omitted by `options.heatmap`'s
    # own filter) rather than a NaN that filter doesn't catch, which would
    # otherwise reach the ECharts series data and `visualMap`'s min/max scan.
    keys = zip(frame["step"], frame["member"], strict=True)
    value_of = {
        key: (None if pd.isna(value) else float(value))
        for key, value in zip(keys, frame["value"], strict=True)
    }
    grid = [[value_of.get((step, member)) for member in member_names] for step in steps]
    return heatmap(steps, member_names, grid, unit=unit)


def _option(frame: pd.DataFrame, params: AttributeParams) -> dict[str, Any]:
    unit = frame.attrs.get("unit")
    unit_str = unit if isinstance(unit, str) else None

    if params.over == "member":
        labels = [str(v) for v in frame["member"]]
        values = [float(v) for v in frame["value"]]
        return categorical_bar(
            labels, values, horizontal=params.chart == "horizontal_bar", unit=unit_str
        )

    if params.chart == "heatmap":
        return _heatmap_option(frame, unit=unit_str)

    steps = list(frame["step"])
    series_values = [None if pd.isna(v) else float(v) for v in frame["value"]]
    datetime_axis = bool(frame.attrs.get("datetime_axis", True))
    return time_series(
        steps,
        [(params.source, series_values)],
        kind=cast("Literal['line', 'area']", params.chart),
        unit=unit_str,
        datetime_axis=datetime_axis,
    )


class AttributeKind(PlotKind[AttributeParams]):
    name = "attribute"
    title = "Attribute"
    needs_results = False
    chart_types: tuple[ChartType, ...] = (
        "bar",
        "horizontal_bar",
        "line",
        "area",
        "heatmap",
    )
    default_chart: ChartType = "horizontal_bar"
    params_model = AttributeParams

    def frame_defaults(self, params: AttributeParams) -> FrameDefaults:
        # `component`/`source` carry no default (`AttributeParams`), so
        # discovery's own probe (`service._discovery_probe`) can leave them
        # genuinely unset via `model_construct` - the `getattr` default
        # covers that case; a real `compute`/`option` call always has both.
        component = getattr(params, "component", "")
        source = getattr(params, "source", "")
        title = f"{component} {source}".strip()
        return FrameDefaults(title=title or self.title, subtitle=None, unit=None)

    def compute(self, sql: RecordSQL, params: AttributeParams) -> pd.DataFrame:
        return _attribute_frame(sql, params)

    def option(self, frame: pd.DataFrame, params: AttributeParams) -> dict[str, Any]:
        return _option(frame, params)
