"""Functions for generating PyPSA statistics and plots"""

import difflib
import json
import logging
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

import pandas as pd
import pypsa

from pypsa_app.backend.cache import cache
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.networks.load import load_network_service
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.serializers import SerializedDataFrame, serialize_df
from recordstats.views import has_results

logger = logging.getLogger(__name__)


class StatisticResampleError(DomainError):
    """`resample` asked of a statistic that has no time axis."""

    status_code = 422


class NoResultsError(DomainError):
    """A results-based statistic asked of a network that was never solved."""

    status_code = 422


class StatisticGroupsError(DomainError):
    """`groups` or `drop` asked of a statistic whose rows carry no carrier level."""

    status_code = 422


# Below this share of the frame's absolute total, the carriers `groups` left
# unlisted are dropped rather than kept as one "other" row.
GROUP_OTHER_FLOOR = 0.01
_OTHER = "other"
_CARRIER = "carrier"


def _carrier_level(frame: pd.DataFrame | pd.Series, what: str) -> int:
    names = list(frame.index.names)
    if _CARRIER not in names:
        msg = (
            f"{what} needs rows grouped by carrier (groupby='carrier'); "
            "this answer has no carrier level"
        )
        raise StatisticGroupsError(msg)
    return names.index(_CARRIER)


def _with_carrier_level(
    frame: pd.DataFrame | pd.Series, level: int, values: pd.Index
) -> pd.DataFrame | pd.Series:
    """The frame with its carrier level replaced, the other levels kept."""
    index = frame.index
    if isinstance(index, pd.MultiIndex):
        arrays = [index.get_level_values(i) for i in range(index.nlevels)]
        arrays[level] = values
        return frame.set_axis(pd.MultiIndex.from_arrays(arrays, names=index.names))
    return frame.set_axis(pd.Index(values, name=_CARRIER))


def _row_abs(frame: pd.DataFrame | pd.Series) -> pd.Series:
    values = frame.abs()
    return values.sum(axis=1) if isinstance(values, pd.DataFrame) else values


def _drop_carriers(
    frame: pd.DataFrame | pd.Series, drop: list[str]
) -> tuple[pd.DataFrame | pd.Series, list[str]]:
    """Rows whose carrier is listed in `drop` removed, and a note saying so."""
    level = _carrier_level(frame, "drop")
    carriers = frame.index.get_level_values(level).astype(str)
    dropped = sorted(set(carriers) & set(drop))
    if not dropped:
        return frame, []
    kept = frame.loc[~carriers.isin(dropped)]
    return kept, [f"dropped: {', '.join(dropped)}"]


def _apply_groups(
    frame: pd.DataFrame | pd.Series, groups: dict[str, list[str]]
) -> tuple[pd.DataFrame | pd.Series, list[str]]:
    """Rows summed into the named groups by carrier, other levels kept.

    Carriers no group lists are summed into "other", kept when they hold
    at least `GROUP_OTHER_FLOOR` of the frame's absolute total and dropped
    otherwise; either way the note names them.
    """
    level = _carrier_level(frame, "groups")
    of_carrier = {c: g for g, cs in groups.items() for c in cs}
    carriers = frame.index.get_level_values(level).astype(str)
    grouped = pd.Index([of_carrier.get(c, _OTHER) for c in carriers])
    ungrouped = sorted({c for c in carriers if c not in of_carrier})
    regrouped = _with_carrier_level(frame, level, grouped)
    levels = list(range(regrouped.index.nlevels)) if regrouped.index.nlevels > 1 else 0
    summed = regrouped.groupby(level=levels, sort=False).sum(min_count=1)
    notes: list[str] = []
    if ungrouped:
        row_abs = _row_abs(summed)
        is_other = summed.index.get_level_values(level).astype(str) == _OTHER
        total = float(row_abs.sum())
        share = float(row_abs[is_other].sum()) / total if total else 0.0
        listing = ", ".join(ungrouped)
        if share < GROUP_OTHER_FLOOR:
            summed = summed.loc[~is_other]
            notes.append(
                f"{len(ungrouped)} carriers no group lists dropped ({listing}): "
                f"{share:.1%} of the total"
            )
        else:
            notes.append(
                f"other holds the {len(ungrouped)} carriers no group lists "
                f"({listing}): {share:.1%} of the total"
            )
    return summed, notes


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


_NEAR_CARRIERS = 3


def check_bus_carriers(
    n: pypsa.Network | pypsa.NetworkCollection, parameters: dict[str, Any]
) -> None:
    """Refuse a `bus_carrier` the network has no bus of, naming the fix.

    pypsa's own check only lists the unknown values. The common slip is a
    bus *name* where its carrier was meant (`co2 atmosphere` for `co2`), so
    the message says which asked value is a bus and what that bus carries,
    then the nearest bus carriers. A carrier's nice name passes, as it does
    in pypsa. `bus_carrier` is the only filter the service passes by value;
    `groupby="bus_carrier"` names a level, not a carrier, and is left alone.
    """
    asked = parameters.get("bus_carrier")
    if asked is None:
        return
    wanted = [asked] if isinstance(asked, str) else [str(value) for value in asked]
    # A collection indexes by (network, name); the name is the last level.
    buses = n.c.buses.static
    carriers = n.c.carriers.static
    bus_names = buses.index.get_level_values(-1).astype(str)
    carrier_of_bus = dict(zip(bus_names, buses.carrier.astype(str), strict=True))
    known = set(carrier_of_bus.values())
    carrier_names = carriers.index.get_level_values(-1).astype(str)
    nice_names = {
        str(nice)
        for carrier, nice in zip(carrier_names, carriers.nice_name, strict=True)
        if nice and carrier in known
    }
    unknown = [value for value in wanted if value not in known | nice_names]
    if not unknown:
        return
    lines = [f"Bus carriers {unknown} not in the network."]
    lines += [
        f"{value!r} is a bus, not a carrier; its carrier is {carrier_of_bus[value]!r}."
        for value in unknown
        if value in carrier_of_bus
    ]
    near: list[str] = []
    for value in unknown:
        near += difflib.get_close_matches(
            value, sorted(known), n=_NEAR_CARRIERS, cutoff=0.0
        )
    nearest = list(dict.fromkeys(near))[:_NEAR_CARRIERS]
    if nearest:
        listed = ", ".join(repr(match) for match in nearest)
        lines.append(f"Nearest bus carriers: {listed}.")
    raise ValueError(" ".join(lines))


def get_statistics(
    record_paths: list[str],
    statistic: str,
    parameters: dict[str, Any],
    resample: str | None = None,
    *,
    drop: list[str] | None = None,
    groups: dict[str, list[str]] | None = None,
) -> SerializedDataFrame:
    """Get statistics from network records (handles single or multiple networks).

    `drop` removes the rows of the listed carriers and `groups` sums the
    rest into named groups by carrier (`{"Power": ["CCGT", "OCGT"], ...}`),
    every other index level kept; both need a carrier level. `resample` is a
    pandas offset rule ("3h", "D") applied over the time axis of a
    per-snapshot statistic (`aggregate_time=False`), averaging each bin, so a
    caller bounded in what it can carry gets a coarser series instead of the
    full one. Refused on a statistic without a time axis, and on a
    results-based statistic of an unsolved network. The answer carries the
    distinct `carriers` of its carrier level and `notes` on what `drop` and
    `groups` did.
    """
    require_results(record_paths, statistic)
    service = load_network_service(record_paths, use_cache=True)
    check_bus_carriers(service.n, parameters)
    stats_data = getattr(service.n.statistics, statistic)(**parameters)
    notes: list[str] = []
    if drop:
        stats_data, dropped = _drop_carriers(stats_data, drop)
        notes += dropped
    if groups:
        stats_data, grouped = _apply_groups(stats_data, groups)
        notes += grouped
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

    payload = serialize_df(stats_data)
    if _CARRIER in stats_data.index.names:
        level = list(stats_data.index.names).index(_CARRIER)
        values = stats_data.index.get_level_values(level).astype(str)
        payload["carriers"] = sorted(set(values))
    if notes:
        payload["notes"] = notes
    return payload


class BatchSpec(TypedDict):
    """One statistic in a batch request, as it crosses the task boundary."""

    key: str
    statistic: str
    parameters: NotRequired[dict[str, Any]]
    resample: NotRequired[str | None]
    drop: NotRequired[list[str] | None]
    groups: NotRequired[dict[str, list[str]] | None]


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
                    drop=spec.get("drop"),
                    groups=spec.get("groups"),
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
