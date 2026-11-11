"""A chart definition: the one validation point for a `ChartDefinition`.

The variants in `schemas.charts` say which forms a source draws, how many
networks each takes and whether it needs a time axis; `parse_definition` adds
the facet rules pydantic cannot state.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, get_args

from pydantic import TypeAdapter, ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    StatisticsChart,
)
from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, VALUE

if TYPE_CHECKING:
    from pydantic import BaseModel

__all__ = ["parse_definition", "source_of"]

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
    if isinstance(definition, StatisticsChart) and definition.facet is not None:
        _check_facet(definition, definition.facet)
    if isinstance(definition, StatisticsChart) and definition.marks is not None:
        _check_marks(definition)
    return definition


def _check_marks(definition: StatisticsChart) -> None:
    if not definition.FORMS[definition.form].marks:
        allowed = [name for name, rule in definition.FORMS.items() if rule.marks]
        msg = (
            f"form {definition.form!r} draws no marks; marks work on the "
            f"forms {allowed}"
        )
        raise UnprocessableError(msg)


def _check_facet(definition: StatisticsChart, facet: str) -> None:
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


def _describe(err: ValidationError) -> str:
    parts = []
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"])
        parts.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return "invalid chart definition: " + "; ".join(parts)
