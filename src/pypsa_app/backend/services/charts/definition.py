"""A chart definition: the one validation point for a `ChartDefinition`.

The variants in `schemas.charts` say which forms a source draws, how many
networks each takes and whether it needs a time axis; `parse_definition` adds
the facet rules pydantic cannot state.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, get_args

from pydantic import TypeAdapter, ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import FileWindow
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    CompareChart,
    CompareQuery,
    DispatchChart,
    GeometryChart,
    GridChart,
    StatisticsChart,
    TableChart,
    is_file_bound,
)
from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, VALUE
from recordstats import STATIC_METRICS

if TYPE_CHECKING:
    from pydantic import BaseModel

__all__ = ["bound_files", "compare_refusals", "parse_definition", "source_of"]

_ADAPTER: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)


def source_of(variant: type[BaseModel]) -> str:
    """The `source` tag of a variant: its `source` Literal's one argument."""
    (source,) = get_args(variant.model_fields["source"].annotation)
    return str(source)


def parse_definition(raw: Mapping[str, Any] | ChartDefinition) -> ChartDefinition:
    """Validate `raw` into a `ChartDefinition`, else a `UnprocessableError`.

    A mapping goes through the union (a `ValidationError` becomes a 422 naming
    each field); a variant instance is taken as validated. The facet rules run
    on both, as they are the one thing the variants cannot say for themselves.
    """
    if isinstance(raw, Mapping):
        try:
            definition = _ADAPTER.validate_python(raw)
        except ValidationError as err:
            raise UnprocessableError(_describe(err)) from err
    else:
        definition = raw
    if isinstance(definition, StatisticsChart | TableChart | CompareChart) and (
        definition.facet is not None
    ):
        _check_facet(definition, definition.facet)
    if is_file_bound(definition):
        _check_files(definition)
    if isinstance(definition, StatisticsChart) and definition.marks is not None:
        _check_marks(definition)
    if isinstance(definition, DispatchChart) and definition.query.layout is not None:
        _check_layout(definition)
    if isinstance(definition, CompareChart):
        _check_compare(definition)
    return definition


def _check_marks(definition: StatisticsChart) -> None:
    if not definition.FORMS[definition.form].marks:
        allowed = [name for name, rule in definition.FORMS.items() if rule.marks]
        msg = (
            f"form {definition.form!r} draws no marks; marks work on the "
            f"forms {allowed}"
        )
        raise UnprocessableError(msg)


def _check_layout(definition: DispatchChart) -> None:
    if not definition.FORMS[definition.form].layout:
        allowed = [name for name, rule in definition.FORMS.items() if rule.layout]
        msg = (
            f"form {definition.form!r} takes no layout; layout works on the "
            f"forms {allowed}"
        )
        raise UnprocessableError(msg)


def _check_facet(
    definition: StatisticsChart | TableChart | CompareChart, facet: str
) -> None:
    faceting = [name for name, rule in definition.FORMS.items() if rule.facets]
    if not definition.FORMS[definition.form].facets:
        msg = (
            f"source {definition.source!r} form {definition.form!r} draws no "
            f"facets; facets work on {definition.source}'s forms {faceting}"
        )
        raise UnprocessableError(msg)
    if facet == VALUE:
        msg = f"facet {facet!r} is the measured number, not a dimension to split by"
        raise UnprocessableError(msg)
    if facet in TIME_COLUMNS:
        msg = f"facet {facet!r} is a time column; chart time on x instead"
        raise UnprocessableError(msg)


def compare_refusals(definition: CompareChart) -> dict[str, str]:
    """Each compare form this query cannot take, with the reason."""
    refusals: dict[str, str] = {}
    for form in definition.FORMS:
        reason = _form_refusal(definition, form)
        if reason is not None:
            refusals[form] = reason
    return refusals


def _form_refusal(definition: CompareChart, form: str) -> str | None:
    relative = definition.query.relative
    if relative == "share" and form != "stacked":
        return "relative 'share' suits the 'stacked' form only"
    if relative in ("change", "percent_change") and form not in ("delta", "dots"):
        return f"relative {relative!r} suits the 'delta' and 'dots' forms only"
    if form in ("lines", "scorecard") and relative != "absolute":
        return f"form {form!r} takes relative 'absolute' only, not {relative!r}"
    if form in ("lines", "scorecard") and definition.fold is not None:
        return f"form {form!r} refuses fold"
    facet = definition.facet
    if facet is not None and (
        form in ("dots", "lines", "scorecard")
        or (form == "delta" and facet == "horizon")
    ):
        return f"form {form!r} refuses facet {facet!r}"
    check = {"lines": _lines_refusal, "scorecard": _scorecard_refusal}.get(form)
    return check(definition) if check else None


def _changed_fields(query: CompareQuery) -> set[str]:
    """Query fields set off their default, so a dumped definition reads as given."""
    fields = type(query).model_fields
    return {f for f, info in fields.items() if getattr(query, f) != info.default}


def _scorecard_refusal(definition: CompareChart) -> str | None:
    kept = {"reference", "period", "relative"}
    ignored = sorted(_changed_fields(definition.query) - kept)
    if not ignored:
        return None
    return f"form 'scorecard' reads fixed indicators; it takes no {ignored}"


def _lines_refusal(definition: CompareChart) -> str | None:
    query = definition.query
    if query.metric in STATIC_METRICS:
        return (
            f"form 'lines' needs a metric over time; {query.metric!r} is in "
            "STATIC_METRICS"
        )
    bus = query.bus_carrier
    buses = [bus] if isinstance(bus, str) else (bus or [])
    if query.metric == "prices" and len(buses) != 1:
        return "form 'lines' with 'prices' needs exactly one bus_carrier"
    return None


def _check_compare(definition: CompareChart) -> None:
    query = definition.query
    refusal = compare_refusals(definition).get(definition.form)
    if refusal is not None:
        raise UnprocessableError(refusal)
    if "curve" in _changed_fields(query) and definition.form != "lines":
        msg = f"curve works on the 'lines' form, not {definition.form!r}"
        raise UnprocessableError(msg)
    if query.direction is not None and query.metric != "energy_balance":
        msg = f"direction works on the 'energy_balance' metric, not {query.metric!r}"
        raise UnprocessableError(msg)
    if query.by == "cost_type" and query.metric != "system_cost":
        msg = f"by 'cost_type' works on the 'system_cost' metric, not {query.metric!r}"
        raise UnprocessableError(msg)
    if definition.facet is not None and definition.facet == query.by:
        msg = f"facet {definition.facet!r} repeats query.by; split by something else"
        raise UnprocessableError(msg)
    members = {_normalize(p) for p in definition.networks}
    for key in definition.labels or {}:
        if _normalize(key) not in members:
            msg = f"labels key {key!r} is not one of the networks"
            raise UnprocessableError(msg)
    if query.reference is not None and _normalize(query.reference) not in members:
        msg = f"query.reference {query.reference!r} is not one of the networks"
        raise UnprocessableError(msg)


def _normalize(path: str) -> str:
    return PurePosixPath(path).as_posix()


def _window_file(definition: GridChart | GeometryChart | TableChart) -> str | None:
    window = getattr(definition.query, "window", None)
    return window.file if isinstance(window, FileWindow) else None


def bound_files(definition: ChartDefinition) -> list[str]:
    """The project files a definition reads: `files` plus the window's file,
    normalized and deduped in order. `[]` for a network-bound definition.
    """
    if not is_file_bound(definition):
        return []
    paths = [*definition.files, _window_file(definition)]
    return list(dict.fromkeys(_normalize(p) for p in paths if p is not None))


def _check_files(definition: GridChart | GeometryChart | TableChart) -> None:
    window = _window_file(definition)
    for path in (*definition.files, *([window] if window else [])):
        posix = PurePosixPath(path)
        if posix.is_absolute() or ".." in posix.parts:
            msg = f"file {path!r} must be project-relative, without '..'"
            raise UnprocessableError(msg)
    files = [_normalize(p) for p in definition.files]
    if len(set(files)) != len(files):
        msg = "duplicate file in the chart's files"
        raise UnprocessableError(msg)
    if not isinstance(definition, GeometryChart):
        return
    join = definition.query.join
    if join is None and len(files) > 1:
        msg = "a second file needs query.join naming it"
        raise UnprocessableError(msg)
    if join is not None and files[1:] != [_normalize(join.file)]:
        msg = "query.join.file must be the chart's second file (files[1])"
        raise UnprocessableError(msg)
    if definition.query.category is not None and definition.form != "points":
        msg = f"category works on the 'points' form, not {definition.form!r}"
        raise UnprocessableError(msg)


def _describe(err: ValidationError) -> str:
    parts = []
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"])
        parts.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return "invalid chart definition: " + "; ".join(parts)
