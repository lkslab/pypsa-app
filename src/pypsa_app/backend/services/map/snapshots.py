"""The whole snapshot axis the map's time strip scrubs over."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.backend.schemas.network import (
    CalendarStep,
    MapHorizon,
    MapSnapshotsResponse,
)
from recordstats import open_record

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats import Step


CALENDAR_HOURS: dict[CalendarStep, int] = {"M": 720, "W": 168, "D": 24}


def median_spacing_hours(snapshots: pd.Index) -> float:
    """The median gap between consecutive snapshots in hours, 1 with fewer than two."""
    if len(snapshots) < 2:  # noqa: PLR2004
        return 1.0
    gaps = pd.DatetimeIndex(snapshots).to_series().diff().dropna()
    return float(gaps.median() / pd.Timedelta(hours=1))


def offered_steps(snapshots: pd.Index, *, is_datetime: bool) -> list[Step]:
    """`all`, `snapshot` and each calendar step longer than the median gap."""
    if not is_datetime:
        return ["all", "snapshot"]
    spacing = median_spacing_hours(snapshots)
    calendar: list[Step] = [
        step for step, hours in CALENDAR_HOURS.items() if hours > spacing
    ]
    return ["all", *calendar, "snapshot"]


def network_map_snapshots(record_path: Path) -> MapSnapshotsResponse:
    """The record's whole snapshot axis, ascending, as ISO strings on a timestamp axis
    and the raw index values otherwise.
    """
    with open_record(record_path) as reader:
        reader.require_flat()
        is_datetime = reader.snapshot_is_timestamp
        horizon = reader.horizon()
        values = reader.snapshots()
        snapshots = (
            [pd.Timestamp(value).isoformat() for value in values]
            if is_datetime
            else [str(value) for value in values]
        )
        return MapSnapshotsResponse(
            datetime=is_datetime,
            horizon=None if horizon is None else MapHorizon(**horizon),
            snapshots=snapshots,
            steps=(
                {step: reader.steps(step).start for step in CALENDAR_HOURS}
                if is_datetime
                else {}
            ),
            offered=offered_steps(values, is_datetime=is_datetime),
        )
