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
        names = network_labels(record_paths)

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


def network_labels(record_paths: list[Path] | list[str]) -> list[str]:
    """A label per record that tells it from the others: the path segments
    left once those every path shares at the front and the end are dropped.

    Two scenarios' `<scenario>/networks/solved_2040.record` read
    `shipped-pathway` and `faster-h2-dri`, two years of one scenario
    `solved_2030` and `solved_2040`. A path that has nothing of its own left
    takes its file name, and a clash a numeric suffix, so no network is
    silently dropped.
    """
    parts = [Path(str(p).removesuffix(".record")).parts for p in record_paths]
    shortest = min((len(p) for p in parts), default=0)
    front = 0
    while front < shortest and len({p[front] for p in parts}) == 1:
        front += 1
    back = 0
    while back < shortest - front and len({p[-1 - back] for p in parts}) == 1:
        back += 1
    labels: list[str] = []
    for segments in parts:
        own = "/".join(segments[front : len(segments) - back])
        name = own or segments[-1]
        candidate, suffix = name, 2
        while candidate in labels:
            candidate = f"{name}_{suffix}"
            suffix += 1
        labels.append(candidate)
    return labels


def load_network_service(
    record_paths: list[str] | list[Path], *, use_cache: bool = True
) -> NetworkService | NetworkCollectionService:
    """One path gets a NetworkService, several get a NetworkCollectionService."""
    if len(record_paths) == 1:
        return NetworkService(record_paths[0], use_cache=use_cache)
    return NetworkCollectionService(record_paths, use_cache=use_cache)
