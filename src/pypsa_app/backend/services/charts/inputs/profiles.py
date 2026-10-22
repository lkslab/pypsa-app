"""What each model region offers a renewable technology, as the model sees it.

`build_renewable_profiles` writes `profile_{tech}.nc` per run: `profile`
(year, time, bus, bin), the per-unit output of the capacity the region could
host, already corrected and clipped; `p_nom_max` (bus, bin), that capacity in
MW; `average_distance` (bus, bin) in km, to the shore for offshore wind.
Regions under the run's minimum capacity factor or potential are left out of
the file, so the model never builds there. A region's capacity factor is the
time mean of its profile; the resource classes (`bin`) and the three offshore
kinds fold into one value per region, potential summed and the rest weighted
by it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import xarray as xr

from pypsa_app.backend.services.charts.inputs.netcdf import NETCDF_LOCK
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["region_values"]

_VARIABLES = ("profile", "p_nom_max", "average_distance")


def _one(path: Path) -> tuple[pd.DataFrame, int]:
    """The per-bus, per-bin values of one profile file, and how many weather
    years it holds (the last is read)."""
    with NETCDF_LOCK, xr.open_dataset(path) as data:
        missing = [v for v in _VARIABLES if v not in data]
        if missing:
            msg = f"{path.name} lacks {', '.join(missing)}: not a renewable profile"
            raise ChartRenderError(msg)
        profile = data["profile"]
        years = int(profile.sizes.get("year", 1))
        if "year" in profile.dims:
            profile = profile.isel(year=-1)
        mean = profile.mean("time")
        frame = xr.Dataset(
            {
                "cf": mean,
                "potential_mw": data["p_nom_max"],
                "distance_km": data["average_distance"],
            }
        ).to_dataframe()
    frame = frame.reset_index()
    frame["bus"] = frame["bus"].astype(str)
    return frame[["bus", "cf", "potential_mw", "distance_km"]], years


def region_values(paths: list[Path]) -> tuple[pd.DataFrame, int]:
    """One row per region over the profile files of one technology (several
    for offshore wind), indexed by bus with the columns `cf` (%),
    `potential_mw` and `distance_km`; and the most weather years a file held."""
    parts = [_one(path) for path in paths]
    rows = pd.concat([frame for frame, _ in parts], ignore_index=True)
    rows = rows.fillna({"cf": 0.0, "potential_mw": 0.0})
    weight = rows["potential_mw"].clip(lower=0.0)
    rows["w_cf"] = rows["cf"] * weight
    rows["w_km"] = rows["distance_km"].fillna(0.0) * weight
    rows["weight"] = weight
    summed = rows.groupby("bus").agg(
        potential_mw=("potential_mw", "sum"),
        w_cf=("w_cf", "sum"),
        w_km=("w_km", "sum"),
        weight=("weight", "sum"),
        cf_plain=("cf", "mean"),
        km_plain=("distance_km", "mean"),
    )
    has = summed["weight"] > 0
    cf = np.where(
        has, summed["w_cf"] / summed["weight"].where(has, 1.0), summed["cf_plain"]
    )
    km = np.where(
        has, summed["w_km"] / summed["weight"].where(has, 1.0), summed["km_plain"]
    )
    out = pd.DataFrame(
        {
            "cf": np.round(cf * 100.0, 2),
            "potential_mw": summed["potential_mw"].round(1),
            "distance_km": np.round(km, 1),
        },
        index=summed.index,
    )
    return out, max(years for _, years in parts)
