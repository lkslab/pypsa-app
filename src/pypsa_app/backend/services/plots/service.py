"""The plot registry's two service entry points: `render_plot`, `kind_infos`.

`render_plot` opens the record's SQL door exactly once per call - uncached
here, a later phase wraps it. `kind_infos` is the discovery payload, deriving
each param field's shape straight off the kind's own pydantic model rather
than a hand-maintained manifest, so a new kind only has to define its model.
"""

from __future__ import annotations

import types
from typing import TYPE_CHECKING, Any, Literal, cast, get_args, get_origin

import pydantic

from pypsa_app.backend.services.map_metrics import RESULT_OUTPUTS
from pypsa_app.backend.services.plots import all_kinds, get_kind
from pypsa_app.backend.services.plots.base import (
    PlotFrame,
    PlotParameterError,
    RenderResult,
    ResultsRequiredError,
)
from pypsa_app.backend.services.record import record_sql
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    import pandas as pd

    from pypsa_app.backend.services.plots.base import PlotKind

__all__ = ["kind_infos", "render_plot"]

_FieldType = Literal["string", "number", "boolean", "enum"]

_FIELD_TYPES: dict[type, _FieldType] = {
    str: "string",
    int: "number",
    float: "number",
    bool: "boolean",
}


def render_plot(
    record_path: Path, kind_name: str, params: Mapping[str, Any]
) -> RenderResult:
    """Validate `params` against `kind_name`'s own model and render it once.

    Raises `UnknownPlotKindError` for an unregistered kind,
    `PlotParameterError` for params the model rejects, and
    `ResultsRequiredError` when the kind needs optimization results the
    record does not carry.
    """
    kind = get_kind(kind_name)
    try:
        parsed = kind.params_model.model_validate(dict(params))
    except pydantic.ValidationError as exc:
        raise PlotParameterError.from_validation(kind_name, exc) from exc

    with record_sql(record_path) as sql:
        if kind.needs_results and not (sql.outputs & RESULT_OUTPUTS):
            raise ResultsRequiredError
        frame = kind.compute(sql, parsed)

    # `frame_defaults(params)` never sees the record, so it can only report a
    # kind-generic unit hint. A kind whose real unit depends on the record
    # (e.g. energy_balance's bus `unit` column) stashes it on the frame it
    # already computed; when present, it overrides that generic hint so the
    # response's heading and its option's axis never disagree.
    frame_defaults = kind.frame_defaults(parsed)
    computed_unit = frame.attrs.get("unit")
    if isinstance(computed_unit, str):
        frame_defaults["unit"] = computed_unit

    return RenderResult(
        kind=kind_name,
        params=parsed.model_dump(mode="json"),
        chart=parsed.chart,
        option=kind.option(frame, parsed),
        frame=_serialize_frame(frame),
        frame_defaults=frame_defaults,
    )


def _serialize_frame(frame: pd.DataFrame) -> PlotFrame:
    """`frame` as JSON-safe columns/rows, every float through `clean_float`."""
    rows: list[list[float | str | None]] = [
        [value if isinstance(value, str) else clean_float(value) for value in row]
        for row in frame.itertuples(index=False)
    ]
    return PlotFrame(columns=[str(c) for c in frame.columns], rows=rows)


def kind_infos() -> list[dict[str, Any]]:
    """The discovery payload: one entry per registered kind, `PlotKindInfo`-shaped."""
    return [_kind_info(kind) for kind in all_kinds()]


def _kind_info(kind: PlotKind[Any]) -> dict[str, Any]:
    default_params = _discovery_probe(kind)
    return {
        "name": kind.name,
        "title": kind.title,
        "needs_results": kind.needs_results,
        "chart_types": list(kind.chart_types),
        "default_chart": kind.default_chart,
        "params": [
            _field_info(name, info)
            for name, info in kind.params_model.model_fields.items()
        ],
        "frame_defaults": kind.frame_defaults(default_params),
    }


def _discovery_probe(kind: PlotKind[Any]) -> pydantic.BaseModel:
    """A `params_model` instance good enough for discovery's `frame_defaults` read.

    Most kinds' models are constructible with no arguments at all. A model
    carrying a genuinely required field with no meaningful default (e.g.
    `attribute`'s `component`/`source`, which must 422 through the model
    itself rather than accept a placeholder name) cannot be - discovery
    never renders with this instance, so `model_construct` (no validation,
    leaving such a field unset) stands in instead. Gated on `is_required()`
    rather than catching the model's own `ValidationError`, so a model whose
    *defaults* happen to fail a validator surfaces that as a real bug in the
    kind, not a false "needs model_construct" signal. `frame_defaults` is
    the one place that must tolerate reading a field this probe left unset.
    """
    if any(f.is_required() for f in kind.params_model.model_fields.values()):
        return cast("pydantic.BaseModel", kind.params_model.model_construct())
    return cast("pydantic.BaseModel", kind.params_model())


def _field_info(name: str, info: pydantic.fields.FieldInfo) -> dict[str, Any]:
    field_type, choices = _field_shape(info.annotation)
    role = (
        info.json_schema_extra.get("role")
        if isinstance(info.json_schema_extra, dict)
        else None
    )
    default = None if info.is_required() else info.default
    return {
        "name": name,
        "type": field_type,
        "default": default,
        "required": info.is_required(),
        "role": role,
        "choices": choices,
    }


def _field_shape(annotation: Any) -> tuple[_FieldType, list[str] | None]:
    """A field's discovery `type`, and its `choices` when it is a `Literal`.

    `X | None` unwraps to `X` first, so an optional field reports the shape
    of its real value rather than falling back to "string".
    """
    origin = get_origin(annotation)
    if origin is Literal:
        return "enum", [str(a) for a in get_args(annotation)]
    if origin is types.UnionType:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return _field_shape(args[0])
    return _FIELD_TYPES.get(annotation, "string"), None
