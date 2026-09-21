"""The plot kind registry: `get_kind`/`all_kinds`, registered by module import.

Fixed V1 order: installed_capacity, optimal_capacity, expanded_capacity,
capex, energy_balance, transmission, marginal_price, attribute. This task
appends the three time-series kinds after the four capacity kinds; a later
task appends its own module's kinds to `_REGISTRY` below in that same order,
so `all_kinds()` stays deterministic without a separate manifest to keep in
sync.
"""

from __future__ import annotations

from typing import Any

from pypsa_app.backend.services.plots.attribute import AttributeKind
from pypsa_app.backend.services.plots.base import PlotKind, UnknownPlotKindError
from pypsa_app.backend.services.plots.capacity import (
    CapexKind,
    ExpandedCapacityKind,
    InstalledCapacityKind,
    OptimalCapacityKind,
)
from pypsa_app.backend.services.plots.energy import EnergyBalanceKind
from pypsa_app.backend.services.plots.price import MarginalPriceKind
from pypsa_app.backend.services.plots.transmission import TransmissionKind

__all__ = ["all_kinds", "get_kind"]

_REGISTRY: tuple[PlotKind[Any], ...] = (
    InstalledCapacityKind(),
    OptimalCapacityKind(),
    ExpandedCapacityKind(),
    CapexKind(),
    EnergyBalanceKind(),
    TransmissionKind(),
    MarginalPriceKind(),
    AttributeKind(),
)

_BY_NAME: dict[str, PlotKind[Any]] = {kind.name: kind for kind in _REGISTRY}


def all_kinds() -> tuple[PlotKind[Any], ...]:
    """Every registered plot kind, in the fixed V1 order."""
    return _REGISTRY


def get_kind(name: str) -> PlotKind[Any]:
    """The registered kind named `name`.

    Raises `UnknownPlotKindError` when no kind carries that name.
    """
    try:
        return _BY_NAME[name]
    except KeyError:
        msg = f"Unknown plot kind '{name}'"
        raise UnknownPlotKindError(msg) from None
