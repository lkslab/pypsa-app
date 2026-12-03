"""The protocol every chart source satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartLint, ChartPayload
    from pypsa_app.backend.services.charts.bind import Bound

Binds = Literal["records", "files"]


class ChartSource[DefinitionT](Protocol):
    """A named way to read bound inputs into a typed payload.

    `DefinitionT` is the `ChartDefinition` variant the source draws; its forms,
    network bound and facet rules are the variant's business, checked by
    `parse_definition` before `render` runs. `title`, `lint` and `check` are the
    source's own words about its definition and payload, reached through
    `title_of`, `lint_of` and `check_definition`.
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

    def title(self, definition: DefinitionT) -> str:
        """The default title of `definition`."""
        ...

    def lint(self, definition: DefinitionT, payload: ChartPayload) -> ChartLint:
        """What `payload` draws, so the agent can check it before citing it."""
        ...

    def check(self, definition: DefinitionT) -> None:
        """Raise `UnprocessableError` for rules that need service constants."""
        ...
