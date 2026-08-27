"""Interactive explore map generation via n.plot.explore()"""

import json
import logging
from typing import Any, cast

from pypsa_app.backend.services.network import NetworkService

logger = logging.getLogger(__name__)


def _build_explore_defaults(n: Any) -> dict[str, Any]:
    """Build rich explore() defaults when optimization results are available."""
    defaults: dict[str, Any] = {"auto_scale": True}

    has_results = any(
        len(n.c[c].dynamic.get("p0", [])) > 0 for c in n.branch_components
    )
    if not has_results:
        return defaults

    try:
        eb = (
            n.statistics.energy_balance(
                groupby=["bus", "carrier"],
                components=["Generator", "Load", "StorageUnit"],
                nice_names=False,
            )
            .groupby(["bus", "carrier"])
            .sum()
        )
        if len(eb) > 0:
            defaults["bus_size"] = eb
            defaults["bus_split_circle"] = True
            defaults["bus_size_max"] = 7000
    except Exception:  # noqa: BLE001 map defaults are best-effort, fall back to none
        logger.warning(
            "Could not compute energy balance for explore defaults",
            exc_info=True,
        )

    try:
        # TODO: re-add "Process" once PyPSA PydeckPlotter supports process_* kwargs
        supported_branches = {"Line", "Link", "Transformer"}
        for c in n.branch_components:
            if c not in supported_branches:
                continue
            p0 = n.c[c].dynamic.get("p0")
            if p0 is not None and len(p0) > 0:
                flow = p0.sum(axis=0)
                key = c.lower()
                defaults[f"{key}_width"] = flow
                defaults[f"{key}_flow"] = flow
        if any(k.endswith("_flow") for k in defaults):
            defaults["branch_width_max"] = 16
            defaults["arrow_size_factor"] = 2
    except Exception:  # noqa: BLE001 map defaults are best-effort, fall back to none
        logger.warning(
            "Could not compute branch flows for explore defaults",
            exc_info=True,
        )

    return defaults


def get_explore(
    file_path: str,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate interactive map from a single network using n.plot.explore()."""
    service = NetworkService(file_path, use_cache=True)
    service.sanitize_carriers_inplace()
    n = service.n

    explore_kwargs = _build_explore_defaults(n)
    explore_kwargs.update(parameters or {})

    deck = n.plot.explore(**explore_kwargs)
    return cast("dict[str, Any]", json.loads(deck.to_json()))
