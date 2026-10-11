"""The recipe protocol every chart recipe satisfies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.spec import ChartSpec


class Recipe(Protocol):
    """A named way to draw records.

    `params_model` validates the stored params, `max_networks` bounds the
    network list, and `lint` marks the recipes a preview may check before
    saving. `records` is aligned with `network_ids`.
    """

    @property
    def name(self) -> str:
        """The registry key."""
        ...

    @property
    def description(self) -> str:
        """What the recipe draws, as the model and the UI read it."""
        ...

    @property
    def params_model(self) -> type[BaseModel]:
        """The params schema."""
        ...

    @property
    def max_networks(self) -> int:
        """The most networks one chart of this recipe draws."""
        ...

    @property
    def lint(self) -> bool:
        """Whether a preview run lints this recipe."""
        ...

    def render(
        self,
        params: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartSpec:
        """Draw `params` over `records`, aligned with `network_ids`."""
        ...
