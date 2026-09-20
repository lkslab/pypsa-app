"""Loading a `pypsa.Network` back out of a record."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.services.record import build_network

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa

logger = logging.getLogger(__name__)


def load_network(record_path: Path) -> pypsa.Network:
    """Build the network stored at ``record_path``.

    Uncached: the export route is this function's one caller, already behind
    the expensive rate limit, and records are immutable, so a fresh build per
    call trades a little CPU for no cache invalidation to reason about.
    """
    network = build_network(record_path)
    logger.debug(
        "Successfully built network from record",
        extra={"record_path": str(record_path)},
    )
    return network
