"""Build the bundled forest mask the map context draws below zoom 7.

OpenFreeMap's tiles carry land cover from zoom 7 only, so a continent's map
had no forests. This reduces the Copernicus Global Land Service land cover
(100 m, 2019, CC-BY-4.0, zenodo.org/records/3939050, the Discrete
Classification map) to a 1/24 degree mask: a cell is forest when its closed
forest (classes 111-116) plus half its open forest (121-126) cover at least
`SHARE` of it. The mask is stored bit-packed in
`services/charts/basemaps/forest_mask.npz` with its bounds.

Run once, with rasterio only for the run:

    uv run --with rasterio python scripts/build_forest_mask.py <the .tif>
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import Window

# 1/1008 degree pixels: 42 of them make a 1/24 degree cell.
BLOCK = 42
SHARE = 0.4
# Rows of cells read at once (a strip of BLOCK * ROWS pixel rows).
ROWS = 24
OUT = Path(__file__).resolve().parents[1] / (
    "src/pypsa_app/backend/services/charts/basemaps/forest_mask.npz"
)


def main(path: str) -> None:
    with rasterio.open(path) as src:
        width = src.width // BLOCK * BLOCK
        height = src.height // BLOCK * BLOCK
        cols, rows = width // BLOCK, height // BLOCK
        west, north = src.transform.c, src.transform.f
        size = src.transform.a * BLOCK
        mask = np.zeros((rows, cols), dtype=bool)
        for top in range(0, rows, ROWS):
            n = min(ROWS, rows - top)
            data = src.read(1, window=Window(0, top * BLOCK, width, n * BLOCK)).reshape(
                n, BLOCK, cols, BLOCK
            )
            closed = ((data >= 111) & (data <= 116)).sum(axis=(1, 3))  # noqa: PLR2004
            open_ = ((data >= 121) & (data <= 126)).sum(axis=(1, 3))  # noqa: PLR2004
            share = (closed + 0.5 * open_) / BLOCK**2
            mask[top : top + n] = share >= SHARE
            print(f"{top + n}/{rows}", end="\r", flush=True)  # noqa: T201
    np.savez_compressed(
        OUT,
        bits=np.packbits(mask, axis=1),
        shape=np.array(mask.shape),
        bounds=np.array([west, north, size]),
    )
    size_mb = OUT.stat().st_size / 1e6
    print(f"\n{OUT} {size_mb:.2f} MB, forest {mask.mean():.1%}")  # noqa: T201


if __name__ == "__main__":
    main(sys.argv[1])
