"""The plot registry's service entry points: `render_plot`, `render_batch`,
`kind_infos`.

`render_plot` validates and normalizes `params` first, then routes the actual
compute - which opens the record's SQL door - through `cache.cached_render`,
so a cache hit never touches the record. `render_batch` fans a list of
resolved specs out to `render_plot`, isolating each spec's `DomainError` into
its own result entry rather than failing the whole batch. `kind_infos` is the
discovery payload, deriving each param field's shape straight off the kind's
own pydantic model rather than a hand-maintained manifest, so a new kind only
has to define its model.
"""

from __future__ import annotations

import logging
import types
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast, get_args, get_origin

import pydantic

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.record import record_version
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.plots import all_kinds, get_kind
from pypsa_app.backend.services.plots.base import (
    BatchErrorPayload,
    BatchItemResult,
    PlotFrame,
    PlotParameterError,
    RecordMissingError,
    RenderResult,
    ResultsRequiredError,
)
from pypsa_app.backend.services.plots.cache import cached_render
from pypsa_app.backend.services.statistics.support import (
    RESULT_OUTPUTS,
    require_flat_record,
)
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    import pandas as pd

    from pypsa_app.backend.services.plots.base import PlotKind

__all__ = [
    "ResolvedBatchSpec",
    "kind_infos",
    "plot_directive",
    "render_batch",
    "render_plot",
]

logger = logging.getLogger(__name__)


class ResolvedBatchSpec(TypedDict):
    """One `PlotBatchSpec`, resolved to a record path (or `None` when unseen)."""

    key: str
    kind: str
    params: dict[str, Any]
    network: str
    record_path: Path | None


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
    `PlotParameterError` for params the model rejects,
    `ResultsRequiredError` when the kind needs optimization results the
    record does not carry, and `UnsupportedRecordShapeError` for a
    multi-period or stochastic record.
    """
    kind = get_kind(kind_name)
    try:
        parsed = kind.params_model.model_validate(dict(params))
    except pydantic.ValidationError as exc:
        raise PlotParameterError.from_validation(kind_name, exc) from exc

    # Normalized before the cache lookup, so `{}` and its explicit-defaults
    # equivalent share one entry, and so a bad param 422s (above) before any
    # cache access happens.
    normalized_params = parsed.model_dump(mode="json")

    def _compute() -> RenderResult:
        # Only reached on a cache miss - a hit must never touch the record,
        # so this existence check and the door it guards both live here.
        if not record_path.exists():
            raise RecordMissingError
        with record_sql(record_path) as sql:
            require_flat_record(sql)
            if kind.needs_results and not (sql.outputs & RESULT_OUTPUTS):
                raise ResultsRequiredError
            frame = kind.compute(sql, parsed)

        # `frame_defaults(params)` never sees the record, so it can only
        # report a kind-generic unit hint. A kind whose real unit depends on
        # the record (e.g. energy_balance's bus `unit` column) stashes it on
        # the frame it already computed; when present, it overrides that
        # generic hint so the response's heading and its option's axis never
        # disagree.
        frame_defaults = kind.frame_defaults(parsed)
        computed_unit = frame.attrs.get("unit")
        if isinstance(computed_unit, str):
            frame_defaults["unit"] = computed_unit

        return RenderResult(
            kind=kind_name,
            params=normalized_params,
            chart=parsed.chart,
            option=kind.option(frame, parsed),
            frame=_serialize_frame(frame),
            frame_defaults=frame_defaults,
        )

    try:
        version = record_version(record_path)
    except OSError as exc:
        raise RecordMissingError from exc
    return cached_render(
        record_path, version, kind_name, normalized_params, compute=_compute
    )


def render_batch(specs: list[ResolvedBatchSpec]) -> dict[str, BatchItemResult]:
    """Render every spec, isolating each one's failure into its own entry.

    An unseen network (`record_path` is `None`) reports 404 without calling
    `render_plot` at all; any `DomainError` `render_plot` raises for a spec -
    an unknown kind, bad params, missing results - becomes that spec's error
    instead of failing the batch. This is the batch's sanctioned
    fault-isolation site: each swallow is logged at WARNING with the spec's
    key and the traceback.
    """
    results: dict[str, BatchItemResult] = {}
    for spec in specs:
        if spec["record_path"] is None:
            results[spec["key"]] = BatchItemResult(
                error=BatchErrorPayload(status=404, detail="Network not found")
            )
            continue
        try:
            result = render_plot(spec["record_path"], spec["kind"], spec["params"])
        except DomainError as exc:
            logger.warning(
                "Batch plot render failed",
                exc_info=True,
                extra={"spec_key": spec["key"], "kind": spec["kind"]},
            )
            results[spec["key"]] = BatchItemResult(
                error=BatchErrorPayload(status=exc.status_code, detail=exc.detail)
            )
            continue
        results[spec["key"]] = BatchItemResult(ok=result)
    return results


_ESCAPE_TARGET = {"\\": "\\\\", '"': '\\"', "\n": "\\n"}


def plot_directive(kind: str, network: str, params: Mapping[str, Any]) -> str:
    """The `::plot{...}` directive text the agent can quote back in a message.

    Matches the frontend's `formatAttrs` grammar (`directive-attrs.ts`)
    exactly: every value double-quoted, `\\`/`"`/newline escaped, `params`
    rendered in the order the caller passes them - `render_plot`'s own
    `normalized_params` already carries the kind's model field order, so
    passing that mapping through unchanged is what keeps a round trip stable.

    A `None`-valued param (e.g. `bus_carrier`'s or `attribute`'s `step`'s own
    default) is dropped rather than rendered as the literal string `"None"`:
    the frontend forwards a directive's params verbatim, and an absent key is
    its convention for "use the kind's own default", while `bus_carrier="None"`
    would 404 as an unknown carrier the moment the model pasted it back.

    One param name cannot round-trip regardless: `attribute`'s required
    `source` collides with the frontend's own named frame attribute of the
    same name (`NAMED_ATTRS` in `plot-node.ts`, which routes `source` to the
    figure's caption rather than into `params`). Left as-is - renaming the
    kind's own param would be the wrong fix for a frontend naming clash.
    """
    attrs = {"kind": kind, "network": network}
    attrs.update(
        {key: _stringify(value) for key, value in params.items() if value is not None}
    )
    body = " ".join(f'{key}="{_escape(value)}"' for key, value in attrs.items())
    return f"::plot{{{body}}}"


def _stringify(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _escape(value: str) -> str:
    return "".join(_ESCAPE_TARGET.get(char, char) for char in value)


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
