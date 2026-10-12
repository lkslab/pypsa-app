"""Loading a `pypsa.Network` back out of a record, cached and collected.

The only module that touches `get_network_cache`, so every reader of a record
as an in-memory network goes through the same LRU.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pypsa

from pypsa_app.backend.cache import get_network_cache
from pypsa_app.backend.kernel.record import build_network
from pypsa_app.backend.utils.validation import validate_path

logger = logging.getLogger(__name__)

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


def load_network(record_path: Path, *, use_cache: bool = True) -> pypsa.Network:
    """Build the network stored at ``record_path``, from cache when it is there.

    Both services load this way, so it lives here rather than being written out
    twice. Records are parquet, so concurrent builds need no lock. The LRU only
    saves the repeated work.
    """
    if use_cache and (cached := get_network_cache().get(record_path)):
        return cached

    network = build_network(record_path)
    logger.debug(
        "Successfully built network from record",
        extra={"record_path": str(record_path), "use_cache": use_cache},
    )
    if use_cache:
        get_network_cache().set(record_path, network)
    return network


class NetworkService:
    """Service for PyPSA network operations (handles single networks)"""

    def __init__(self, record_path: Path | str, *, use_cache: bool = True) -> None:
        """Build the network stored in the record directory at ``record_path``."""
        self.record_path = validate_path(Path(record_path), must_exist=True)
        self.n = load_network(self.record_path, use_cache=use_cache)

    def sanitize_carriers_inplace(self) -> None:
        """Fill in missing carriers and colors before plotting.

        Writes to the network, which is the cached object other readers share.
        Safe because it only fills in what was absent and is idempotent, but it
        is a write, hence the name.
        """
        sanitize_carriers_inplace(self.n)


class NetworkCollectionService:
    """Service for PyPSA network collection operations (handles multiple networks)"""

    def __init__(
        self, record_paths: list[Path] | list[str], *, use_cache: bool = True
    ) -> None:
        """Initialize service by loading networks and creating a collection"""
        record_paths = [Path(p) for p in record_paths]
        names = self._generate_unique_names_from_paths(record_paths)

        networks = {}
        for record_path, name in zip(record_paths, names, strict=True):
            validated = validate_path(record_path, must_exist=True)
            networks[name] = load_network(validated, use_cache=use_cache)

        self.n = pypsa.NetworkCollection(
            list(networks.values()), index=list(networks.keys())
        )

    def sanitize_carriers_inplace(self) -> None:
        """Fill in carriers and colors on every member, in place.

        Same caveat as the single-network version: these are cached objects.
        """
        for network in self.n.networks:
            sanitize_carriers_inplace(network)

    @staticmethod
    def _generate_unique_names_from_paths(record_paths: list[Path]) -> list[str]:
        """Generate unique names for networks based on their record paths"""
        names: list[str] = []
        for path in record_paths:
            # Use filename without extension as name
            name = path.stem
            # Handle duplicates by prepending parent directory
            if name in names:
                name = f"{path.parent.name}_{name}"
            # Index suffix as last resort so no network is silently dropped
            candidate = name
            suffix = 2
            while candidate in names:
                candidate = f"{name}_{suffix}"
                suffix += 1
            names.append(candidate)
        return names


def load_network_service(
    record_paths: list[str] | list[Path], *, use_cache: bool = True
) -> NetworkService | NetworkCollectionService:
    """One path gets a NetworkService, several get a NetworkCollectionService."""
    if len(record_paths) == 1:
        return NetworkService(record_paths[0], use_cache=use_cache)
    return NetworkCollectionService(record_paths, use_cache=use_cache)
