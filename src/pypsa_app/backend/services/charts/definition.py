"""A chart definition: the one validation point for a `ChartDefinition`.

The variants in `schemas.charts` say which forms a source draws, how many
networks each takes and whether it needs a time axis; `parse_definition` adds
the facet rules pydantic cannot state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, get_args

from pydantic import TypeAdapter, ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.services.charts.registry import check_definition

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import BaseModel

__all__ = ["parse_definition", "source_of"]

_ADAPTER: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)


def source_of(variant: type[BaseModel]) -> str:
    """The `source` tag of a variant: its `source` Literal's one argument."""
    (source,) = get_args(variant.model_fields["source"].annotation)
    return str(source)


def parse_definition(raw: Mapping[str, Any] | ChartDefinition) -> ChartDefinition:
    """Validate `raw` into a `ChartDefinition`, else a `UnprocessableError`.

    The union validates a mapping (a `ValidationError` becomes a 422 naming
    each field, the variants' own rules included) and returns a variant
    instance as it is. The source's `check` runs on both.
    """
    try:
        definition = _ADAPTER.validate_python(raw)
    except ValidationError as err:
        raise UnprocessableError(_describe(err)) from err
    check_definition(definition)
    return definition


def _describe(err: ValidationError) -> str:
    parts = []
    for e in err.errors():
        # A rule over the whole variant sits at the bare source tag, which adds nothing.
        whole = e["type"] == "value_error" and len(e["loc"]) == 1
        loc = "" if whole else ".".join(str(p) for p in e["loc"])
        msg = e["msg"].removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "invalid chart definition: " + "; ".join(parts)
