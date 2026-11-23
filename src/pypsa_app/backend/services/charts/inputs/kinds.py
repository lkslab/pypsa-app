"""The file suffixes the chart inputs recognise, shared by describe and the sources."""

from __future__ import annotations

__all__ = ["CSV", "NETCDF", "RASTER", "VECTOR"]

NETCDF = frozenset({".nc", ".nc4", ".netcdf"})
RASTER = frozenset({".tif", ".tiff"})
VECTOR = frozenset({".geojson", ".json"})
CSV = frozenset({".csv"})
