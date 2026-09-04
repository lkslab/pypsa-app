"""Pure pypsa -> pandas extraction, no DB, no filesystem.

Reads a `pypsa.Network` already in memory and turns it into the plain data the
rest of the app stores or plots. Nothing here opens a record or touches a row.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, TypedDict

import pandas as pd

from pypsa_app.backend.utils.serializers import is_nonfinite_float, sanitize_metadata

if TYPE_CHECKING:
    import pypsa


class NetworkDbInfo(TypedDict):
    """Network metadata extracted for database storage, mirroring model fields."""

    name: str
    dimensions: dict[str, Any]
    components_count: dict[str, int]
    meta: dict[str, Any]
    facets: dict[str, Any] | None


_MATPLOTLIB_COLOR_SHORTHANDS = {
    "b": "blue",
    "g": "green",
    "r": "red",
    "c": "cyan",
    "m": "magenta",
    "y": "yellow",
    "k": "black",
    "w": "white",
}


def sanitize_carriers_inplace(n: pypsa.Network) -> None:
    """Add missing carriers, assign colors, and spell the colors for Plotly.

    Plotly.js does not accept matplotlib's single-character shorthands.
    """
    n.c.carriers.add_missing_carriers()
    n.c.carriers.assign_colors()
    # TODO-framework should be moved to obj.sanitize
    carriers = n.c.carriers.static
    if "color" in carriers.columns:
        carriers["color"] = carriers["color"].replace(_MATPLOTLIB_COLOR_SHORTHANDS)


def extract_network_info(n: pypsa.Network) -> NetworkDbInfo:
    """Metadata for the database row, read off an in-memory network.

    Called on the network the import just converted, so ingest never opens the
    record it has only that second written.
    """
    facets: dict[str, Any] = {}
    if carriers := _extract_carriers(n):
        facets["carriers"] = carriers
    if countries := _extract_countries(n):
        facets["countries"] = countries

    return {
        "name": n.name,
        "dimensions": _extract_dimensions(n),
        "components_count": {
            c.name: len(c) for c in n.components if not c.name.endswith("Type")
        },
        "meta": sanitize_metadata(dict(n.meta)) if n.meta else {},
        "facets": facets or None,
    }


def _extract_dimension(idx: pd.Index) -> dict[str, Any]:
    """Extract count, start, end, freq for a single dimension index."""
    info: dict[str, Any] = {"count": len(idx)}
    if len(idx) > 0:
        info["start"] = pd.Timestamp(idx[0]).isoformat()
        info["end"] = pd.Timestamp(idx[-1]).isoformat()
    if len(idx) >= 3:  # noqa: PLR2004
        with contextlib.suppress(ValueError, TypeError):
            info["freq"] = pd.infer_freq(idx)
    return info


def _extract_dimensions(network: pypsa.Network) -> dict[str, Any]:
    """Extract dimensions payload for timesteps, periods, scenarios."""
    snapshots = network.snapshots
    if isinstance(snapshots, pd.MultiIndex):
        level = "timestep" if "timestep" in snapshots.names else snapshots.names[-1]
        timesteps_idx = snapshots.get_level_values(level).unique()
    else:
        timesteps_idx = snapshots

    return {
        "timesteps": _extract_dimension(timesteps_idx),
        "periods": _extract_dimension(pd.Index(network.investment_periods)),
        "scenarios": _extract_dimension(pd.Index(network.scenarios)),
    }


def _extract_carriers(network: pypsa.Network) -> dict[str, dict[str, Any]]:
    """Extract bus carrier information from the network"""
    buses = network.c.buses.static
    carriers_df = network.c.carriers.static
    carriers = {}
    for carrier_name in buses.carrier.unique():
        carrier_info = {}
        if carrier_name in carriers_df.index:
            carrier_info = {
                k: v
                for k, v in carriers_df.loc[carrier_name].to_dict().items()
                if not is_nonfinite_float(v)
            }
        carriers[carrier_name] = carrier_info

    return carriers


def _extract_countries(network: pypsa.Network) -> list[str]:
    """Extract unique countries from the network buses"""
    buses = network.c.buses.static
    if not len(buses) or "country" not in buses.columns:
        return []

    countries = buses["country"].dropna().unique()
    return sorted(countries)
