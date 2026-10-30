"""The whole snapshot axis the map's time strip scrubs over."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.backend.schemas.network import MapHorizon, MapSnapshotsResponse
from recordstats import open_record

if TYPE_CHECKING:
    from pathlib import Path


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
        )
