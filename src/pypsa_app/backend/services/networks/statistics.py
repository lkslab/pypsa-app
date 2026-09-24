"""Functions for generating PyPSA statistics and plots"""

import json
import logging
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

import pandas as pd

from pypsa_app.backend.cache import cache
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.networks.load import load_network_service
from pypsa_app.backend.services.record import has_results
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.serializers import SerializedDataFrame, serialize_df

logger = logging.getLogger(__name__)


class StatisticResampleError(DomainError):
    """`resample` asked of a statistic that has no time axis."""

    status_code = 422


class NoResultsError(DomainError):
    """A results-based statistic asked of a network that was never solved."""

    status_code = 422


# The statistics an unsolved network answers: they read the installed
# capacities, inputs, and nothing off the solve. Everything else reads the
# dispatch or the optimised capacities, which an unsolved network lacks, and
# comes back as a table of missing values rather than an error, so it is
# refused up front.
RESULT_FREE_STATISTICS: frozenset[str] = frozenset(
    {"installed_capacity", "installed_capex"}
)


def require_results(record_paths: list[str], statistic: str) -> None:
    """Refuse `statistic` when one of the records holds no optimisation results.

    Read off the records, not the built networks: pypsa's own `is_solved`
    hangs on `objective`, which never survives the record round trip.
    """
    if statistic in RESULT_FREE_STATISTICS:
        return
    unsolved = [p for p in record_paths if not has_results(Path(p))]
    if unsolved:
        which = "the network" if len(record_paths) == 1 else f"{len(unsolved)} networks"
        msg = (
            f"{statistic} needs optimisation results and {which} carries none: "
            "it was never solved. Only installed_capacity and installed_capex "
            "can be read off an unsolved network."
        )
        raise NoResultsError(msg)


def get_statistics(
    record_paths: list[str],
    statistic: str,
    parameters: dict[str, Any],
    resample: str | None = None,
) -> SerializedDataFrame:
    """Get statistics from network records (handles single or multiple networks).

    `resample` is a pandas offset rule ("3h", "D") applied over the time
    axis of a per-snapshot statistic (`aggregate_time=False`), averaging
    each bin, so a caller bounded in what it can carry gets a coarser
    series instead of the full one. Refused on a statistic without a
    time axis, and on a results-based statistic of an unsolved network.
    """
    require_results(record_paths, statistic)
    service = load_network_service(record_paths, use_cache=True)
    stats_data = getattr(service.n.statistics, statistic)(**parameters)
    if resample:
        if not isinstance(stats_data, pd.DataFrame) or not isinstance(
            stats_data.columns, pd.DatetimeIndex
        ):
            msg = f"{statistic} has no time axis to resample; drop `resample`"
            raise StatisticResampleError(msg)
        stats_data = stats_data.T.resample(resample).mean().T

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
    resample: NotRequired[str | None]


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
                    resample=spec.get("resample"),
                )
            }
        except Exception as e:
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
    require_results(record_paths, statistic)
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
