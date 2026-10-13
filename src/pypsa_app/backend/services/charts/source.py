"""The protocol every chart source satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.definition import Source
    from pypsa_app.backend.services.charts.spec import ChartSpec


class ChartSource(Protocol):
    """A named way to read records into a tidy frame and draw it.

    `query_model` validates the source's query; which forms it draws and over how
    many networks is the `FORMS` table's business. `records` is aligned with
    `network_ids`.
    """

    @property
    def name(self) -> Source:
        """The registry key."""
        ...

    @property
    def description(self) -> str:
        """What the source reads, as the model and the UI read it."""
        ...

    @property
    def query_model(self) -> type[BaseModel]:
        """The query schema."""
        ...

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,
    ) -> ChartSpec:
        """Draw `query` as `form` over `records`, aligned with `network_ids`.

        `facet` splits the chart into panels; only sources whose forms facet
        use it, `parse_definition` refuses it for the rest.
        """
        ...
