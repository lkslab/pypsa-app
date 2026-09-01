"""Functions for generating PyPSA statistics and plots"""

import json
import logging
from typing import Any, NotRequired, TypedDict, cast

from pypsa_app.backend.cache import cache
from pypsa_app.backend.services.network import (
    load_network_service,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.serializers import SerializedDataFrame, serialize_df

logger = logging.getLogger(__name__)


def get_statistics(
    record_paths: list[str], statistic: str, parameters: dict[str, Any]
) -> SerializedDataFrame:
    """Get statistics from network records (handles single or multiple networks)"""
    service = load_network_service(record_paths, use_cache=True)
    stats_data = getattr(service.n.statistics, statistic)(**parameters)

    logger.debug(
        "Retrieved statistics",
        extra={
            "statistic": statistic,
            "parameters": parameters,
            "num_networks": len(record_paths),
        },
    )

    return serialize_df(stats_data)


class BatchSpec(TypedDict):
    """One statistic in a batch request, as it crosses the task boundary."""

    key: str
    statistic: str
    parameters: NotRequired[dict[str, Any]]


def get_statistics_batch(
    record_paths: list[str], specs: list[BatchSpec]
) -> dict[str, dict[str, Any]]:
    """Run several statistics over one load of the same networks.

    Each spec goes through the same cached single-statistic call with the same
    kwargs, so a batch and a single request share cache entries. Failures are
    per key: one statistic a network cannot answer must not lose the others.
    """
    cached = cache("statistics", ttl=settings.plot_cache_ttl)(get_statistics)
    # Warm the network cache once, so the per-spec calls all hit the same load.
    load_network_service(record_paths, use_cache=True)

    results: dict[str, dict[str, Any]] = {}
    for spec in specs:
        try:
            results[spec["key"]] = {
                "ok": cached(
                    record_paths=record_paths,
                    statistic=spec["statistic"],
                    parameters=spec.get("parameters") or {},
                )
            }
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "Batch statistic failed",
                exc_info=True,
                extra={"key": spec.get("key"), "statistic": spec.get("statistic")},
            )
            results[spec["key"]] = {"error": sanitize_task_error(e)}
    return results


def get_plot(
    record_paths: list[str], statistic: str, plot_type: str, parameters: dict[str, Any]
) -> dict[str, Any]:
    """Generate plot from network records (handles single or multiple networks)"""
    service = load_network_service(record_paths, use_cache=True)
    service.sanitize_carriers_inplace()

    plot_method = getattr(service.n.statistics, statistic).iplot
    fig = getattr(plot_method, plot_type)(**parameters)

    logger.debug(
        "Generated plot",
        extra={
            "statistic": statistic,
            "plot_type": plot_type,
            "num_networks": len(record_paths),
            "parameters": parameters,
        },
    )
    return cast("dict[str, Any]", json.loads(fig.to_json()))
