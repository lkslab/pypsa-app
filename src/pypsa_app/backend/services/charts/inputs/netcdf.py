"""One reader at a time for a run's netCDF files.

The netCDF4 and HDF5 libraries under xarray are not thread-safe, and the api
renders a report's charts in parallel threads: two maps opening their files
at once fail with "NetCDF: HDF error" or take the process down. Every read in
`inputs/` holds `NETCDF_LOCK` from opening a file until the last value it
needs is loaded; the reads are short beside the rest of a render.
"""

from __future__ import annotations

import threading

__all__ = ["NETCDF_LOCK"]

NETCDF_LOCK = threading.RLock()
