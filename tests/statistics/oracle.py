"""pypsa's own `n.statistics` as the parity oracle, in the engine's tidy shape.

The oracle calls pypsa with `nice_names=False, drop_zero=False` and rounding
off (`round=0` is falsy to pypsa, which then skips `df.round`), melts its
Series or period-column DataFrame into the tidy frame, and compares after
dropping zero and NaN rows on both sides.

Some pypsa calls pass `round=None` to an inner call, which then rounds to the
module option (5 decimals): `market_value`'s denominator and the withdrawal
weights of `prices`. The oracle zeroes that option, so a tiny denominator is
not rounded to 0 (an `inf` in pypsa) and the engine is compared to pypsa's
arithmetic, not to its rounding.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pypsa

if TYPE_CHECKING:
    from pypsa_app.backend.services.statistics.query import (
        StatisticsFrame,
        StatisticsQuery,
    )
    from tests.statistics.fixtures import Fixture

RTOL = 1e-6
ATOL = 1e-6


def pypsa_kwargs(query: StatisticsQuery) -> dict[str, Any]:
    """`query` as the keyword arguments of the same pypsa statistics method."""
    kwargs: dict[str, Any] = {}
    if query.groupby is not None:
        kwargs["groupby"] = False if query.groupby is False else list(query.groupby)
    filters = query.filters
    for field in ("carrier", "bus_carrier", "at_port", "components"):
        value = getattr(filters, field)
        if value is not None:
            kwargs[field] = value
    if query.groupby_time is not None:
        kwargs["groupby_time"] = (
            False if query.groupby_time == "none" else query.groupby_time
        )
    if query.storage:
        kwargs["storage"] = True
    if query.cost_types is not None:
        kwargs["cost_types"] = list(query.cost_types)
    if query.direction is not None:
        kwargs["direction"] = query.direction
    if "weighting" in query.model_fields_set:
        kwargs["weighting"] = query.weighting
    return kwargs


def tidy(result: pd.Series | pd.DataFrame) -> pd.DataFrame:
    """pypsa's result as tidy rows: its index levels, then `value`.

    A DataFrame has the period (or snapshot) axis as columns, melted to a
    level of that name. A multi-period network's snapshot axis is the pair
    `(period, timestep)`, both melted, `timestep` renamed to the engine's
    `snapshot`.
    """
    if isinstance(result, pd.DataFrame):
        if isinstance(result.columns, pd.MultiIndex):
            stacked = result.stack(  # noqa: PD013
                level=list(range(result.columns.nlevels)), future_stack=True
            )
            frame = stacked.rename("value").reset_index()
            return frame.rename(columns={"timestep": "snapshot"})
        axis = result.columns.name or "period"
        stacked = result.rename_axis(columns=axis).stack(future_stack=True)  # noqa: PD013
        return stacked.rename("value").reset_index()
    return result.rename("value").reset_index()


def pypsa_statistics(query: StatisticsQuery, fixture: Fixture) -> pd.DataFrame:
    """pypsa's answer to `query`, tidy, with a `network` column for a collection."""
    kwargs = pypsa_kwargs(query)
    frames = []
    for member in fixture.members:
        method = getattr(member.network.statistics, query.metric)
        # `prices` is per bus and takes no `nice_names`.
        names = {} if query.metric == "prices" else {"nice_names": False}
        with pypsa.option_context("params.statistics.round", 0):
            result = method(drop_zero=False, round=0, **names, **kwargs)
        tidied = tidy(result)
        if query.metric == "prices":
            # pypsa loses the index name when a bus has no weight row to align.
            tidied = tidied.rename(columns={"index": "name"})
        frames.append(tidied.assign(network=member.id))
    frame = pd.concat(frames, ignore_index=True)
    if len(fixture.members) == 1:
        frame = frame.drop(columns="network")
    return frame


def _has_no_values(frame: pd.DataFrame) -> bool:
    return bool((frame["value"].isna() | (frame["value"].abs() <= ATOL)).all())


def _normalised(frame: pd.DataFrame, dimensions: list[str]) -> pd.DataFrame:
    kept = frame[[*dimensions, "value"]].copy()
    kept = kept[kept["value"].notna() & (kept["value"].abs() > ATOL)]
    for column in dimensions:
        kept[column] = kept[column].astype(str)
    return kept.set_index(dimensions).sort_index()


def parity_failure(engine: StatisticsFrame, oracle: pd.DataFrame) -> str | None:
    """Why the engine's frame differs from pypsa's, or `None` when they agree."""
    dimensions = list(engine.dimensions)
    expected_dimensions = [c for c in oracle.columns if c != "value"]
    if _has_no_values(oracle) and _has_no_values(engine.frame):
        # pypsa answers an empty result with a bare (component, name) index.
        return None
    if sorted(dimensions) != sorted(expected_dimensions):
        return f"dimensions differ: engine {dimensions}, pypsa {expected_dimensions}"
    ours = _normalised(engine.frame, dimensions)
    theirs = _normalised(oracle, dimensions)
    if ours.index.duplicated().any() or theirs.index.duplicated().any():
        return "a frame repeats a row of its dimensions"
    both = ours.join(theirs, how="outer", lsuffix="_engine", rsuffix="_pypsa")
    missing = both[both.isna().any(axis=1)]
    if not missing.empty:
        return f"rows present on one side only:\n{missing.head(20)}"
    close = np.isclose(both["value_engine"], both["value_pypsa"], rtol=RTOL, atol=ATOL)
    if not close.all():
        return f"values differ:\n{both[~close].head(20)}"
    return None
