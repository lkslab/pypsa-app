"""The plot registry's abstract contract: what every registered kind implements.

A `PlotKind` is stateless and reused across requests (the registry holds one
instance per kind, `services.plots.all_kinds`). It never touches
`pypsa.Network` or `datarecord` directly - `compute` takes the record's SQL
door (`recordstats.views.RecordSQL`) and returns a tidy `pd.DataFrame`, `option`
turns that frame into an ECharts option. Generic over its own pydantic params
model (`ParamsT`) so a concrete kind's `compute`/`option`/`frame_defaults`
see their own fields typed, while the registry itself stores kinds
heterogeneously as `PlotKind[Any]`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict

import pandas as pd
from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.statistics import time as time_module

if TYPE_CHECKING:
    from pydantic import ValidationError

    from pypsa_app.backend.services.statistics.time import MapHorizon
    from recordstats.time import Step
    from recordstats.views import RecordSQL

__all__ = [
    "BatchErrorPayload",
    "BatchItemResult",
    "ChartType",
    "FrameDefaults",
    "PlotFrame",
    "PlotKind",
    "PlotParameterError",
    "PlotStep",
    "RecordMissingError",
    "RenderResult",
    "ResultsRequiredError",
    "UnknownPlotKindError",
    "automatic_step",
    "resolve_step",
]

ChartType = Literal["bar", "horizontal_bar", "stacked_bar", "line", "area", "heatmap"]

# A plot kind's own `step` vocabulary - unlike the map lens' shared `Step`, a
# plot never offers a degenerate single-bucket `"all"`; `None` (the model's
# own default) is how a client asks for `automatic_step` instead.
PlotStep = Literal["M", "W", "D", "snapshot"]

# `automatic_step` owns these thresholds, no longer shared with `time.py`.
_HOUR_THRESHOLD = 72.0
_DAY_THRESHOLD = 24.0 * 90.0


def automatic_step(horizon: MapHorizon | None, *, is_datetime: bool) -> Step:
    """The step a plot kind resolves its own `params.step is None` to.

    The map lens' `time.effective_step` reads a missing step as `"all"` (one
    whole-horizon bucket) because the map's own scrubber always names a
    resolution explicitly. A plot kind's `Automatic` option
    (`frontend/.../ParamsPopover.tsx`) instead omits `step` to ask the
    backend to pick a sensible resolution for the horizon - a client-facing
    default a plot keeps and the map does not. Always `"snapshot"` off a
    non-timestamp axis, otherwise `"snapshot"` up to 72h, `"D"` up to 90
    days, `"W"` beyond (an empty `horizon` reads as a zero-hour span, so it
    resolves to `"snapshot"` too).
    """
    if not is_datetime:
        return "snapshot"
    span_hours = 0.0
    if horizon is not None:
        span_hours = (
            pd.Timestamp(horizon["end"]) - pd.Timestamp(horizon["start"])
        ).total_seconds() / 3600.0
    if span_hours <= _HOUR_THRESHOLD:
        return "snapshot"
    if span_hours <= _DAY_THRESHOLD:
        return "D"
    return "W"


def resolve_step(sql: RecordSQL, step: Step | None, *, is_datetime: bool) -> Step:
    """The window step a plot kind buckets by: `step` verbatim, else
    `automatic_step` off the record's own horizon (an `Automatic` chart
    option omitting `step`), then coerced onto the axis kind exactly like
    `time.effective_step`. The one call every plot kind's `step is None`
    resolution shared before this helper existed.
    """
    if step is None:
        horizon = time_module.horizon(time_module.axis(sql), is_datetime=is_datetime)
        step = automatic_step(horizon, is_datetime=is_datetime)
    return time_module.effective_step(step, is_datetime=is_datetime)


class FrameDefaults(TypedDict):
    """A kind's own wording for the frame it renders, before any override."""

    title: str
    subtitle: str | None
    unit: str | None


class PlotFrame(TypedDict):
    """The rendered chart's data, column-oriented, JSON-safe values only."""

    columns: list[str]
    rows: list[list[float | str | None]]


class RenderResult(TypedDict):
    """`services.plots.service.render_plot`'s whole return value."""

    kind: str
    params: dict[str, Any]
    chart: ChartType
    option: dict[str, Any]
    frame: PlotFrame
    frame_defaults: FrameDefaults


class BatchErrorPayload(TypedDict):
    """One `render_batch` failure: an HTTP-shaped status/detail pair."""

    status: int
    detail: str


class BatchItemResult(TypedDict):
    """One `services.plots.service.render_batch` entry - exactly one key set.

    A plain `dict[str, Any]` let a typo in either key (`"ok"`/`"error"`) slip
    past both the producer and `routes.plots._to_batch_item`; this TypedDict
    makes mypy check both sides instead.
    """

    ok: NotRequired[RenderResult]
    error: NotRequired[BatchErrorPayload]


class UnknownPlotKindError(DomainError):
    """No registered plot kind carries this name."""

    status_code = 404


class PlotParameterError(DomainError):
    """`params` failed validation - the model's own, or a kind's runtime check.

    `detail` reaches the client verbatim, never pydantic's raw error payload.
    `from_validation` builds the message for a failed `params_model` parse;
    a kind's `compute` raises the plain constructor directly for a check
    validation alone cannot make (e.g. a `source` name that only resolves to
    a categorical column once the record is open).
    """

    status_code = 422

    @classmethod
    def from_validation(cls, kind: str, exc: ValidationError) -> PlotParameterError:
        fields = sorted(
            {".".join(str(part) for part in e["loc"]) for e in exc.errors()}
        )
        return cls(f"Invalid parameters for plot '{kind}': {', '.join(fields)}")


class RecordMissingError(DomainError):
    """The network row's record directory is gone from disk.

    Checked from inside `render_plot`'s compute closure rather than by the
    route, so the check - like the record open it guards - only happens on a
    cache miss; a cache hit must answer from the cache even after the record
    directory is deleted, which the route can't tell apart from a live one
    without asking the cache first.
    """

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Network record not found")


class ResultsRequiredError(DomainError):
    """A `needs_results` kind was asked for against a record with no results."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("The network has no optimization results")


class PlotKind[ParamsT: BaseModel](ABC):
    """One registered chart: its identity, its params, how to compute and draw it.

    `params_model` is a pydantic model, `extra="forbid"`, normally
    constructible with no arguments at all (every field carries a default,
    `chart` defaulting to `default_chart`) so discovery
    (`services.plots.service.kind_infos`) can build one to read
    `frame_defaults` off. A kind may instead give a field no default at all
    when the client must always name it (e.g. `attribute`'s `component`/
    `source`, which must 422 through the model rather than 404 through the
    record on a name the client never sent); `kind_infos`'s own probe
    (`service._discovery_probe`) falls back to `model_construct` for such a
    model, and that kind's `frame_defaults` must tolerate reading a field
    left unset that way. Cross-field chart validity (a kind whose
    `chart_types` don't all make sense with every other param combination)
    belongs in the model's own validators, not here.
    """

    name: str
    title: str
    needs_results: bool
    chart_types: tuple[ChartType, ...]
    default_chart: ChartType
    params_model: type[ParamsT]

    @abstractmethod
    def frame_defaults(self, params: ParamsT) -> FrameDefaults:
        """This kind's title/subtitle/unit for `params`, before any client override."""

    @abstractmethod
    def compute(self, sql: RecordSQL, params: ParamsT) -> pd.DataFrame:
        """The chart's data, read through `sql`. Never builds a `pypsa.Network`."""

    @abstractmethod
    def option(self, frame: pd.DataFrame, params: ParamsT) -> dict[str, Any]:
        """`frame` as an ECharts option. Never carries a `title` key."""
