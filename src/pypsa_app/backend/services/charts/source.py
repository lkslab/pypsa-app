"""The protocol every chart source satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartPayload
    from pypsa_app.backend.services.charts.bind import Bound

Binds = Literal["records", "files"]


class ChartSource[DefinitionT](Protocol):
    """A named way to read bound inputs into a typed payload.

    `DefinitionT` is the `ChartDefinition` variant the source draws; its forms,
    network bound and facet rules are the variant's business, checked by
    `parse_definition` before `render` runs.
    """

    @property
    def name(self) -> str:
        """The registry key, the variant's `source` tag."""
        ...

    @property
    def binds(self) -> Binds:
        """Whether the source draws network records or run files."""
        ...

    def render(self, definition: DefinitionT, bound: Bound) -> ChartPayload:
        """The payload of the validated `definition` over `bound`."""
        ...
