"""The protocol every chart source satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload


class ChartSource[DefinitionT](Protocol):
    """A named way to read records into a typed payload.

    `DefinitionT` is the `ChartDefinition` variant the source draws; its forms,
    network bound and facet rules are the variant's business, checked by
    `parse_definition` before `render` runs. `records` is aligned with
    `network_ids`.
    """

    @property
    def name(self) -> str:
        """The registry key, the variant's `source` tag."""
        ...

    def render(
        self,
        definition: DefinitionT,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartPayload:
        """The payload of the validated `definition` over `records`."""
        ...
