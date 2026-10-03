"""Regenerate the solved SciGRID-DE seed network.

Produces `scigrid-de.nc`, the German example network the preview seed imports.
Source is PyPSA's `scigrid_de` example; the three-line capacity bump and the
0.7 contingency headroom are the standard scigrid LOPF tutorial fix that makes
the network feasible. Solved once with HiGHS and committed, so deploys import a
static file rather than re-solving. Run from the repo root: `uv run python
scripts/build_scigrid_de.py`.

The example names buses, lines and loads with bare integers; PyPSA's record
import deduplicates those clashes itself. It also keeps one dtype per attribute
name across component types, so the Bus columns the example stores as text
(`voltage`, `frequency`) are cast to float to agree with Line's.
"""

from pathlib import Path

import pandas as pd
import pypsa

OUT = Path(__file__).parent / "seed-networks" / "scigrid-de.nc"

# Lines that otherwise leave the dispatch infeasible, per the PyPSA tutorial.
_RELIEVED_LINES = ["316", "527", "602"]
_RELIEVED_S_NOM = 1715.0

# Bus columns the example stores as text but Line declares as float.
_FLOAT_BUS_COLUMNS = ["voltage", "frequency"]


def main() -> None:
    n = pypsa.examples.scigrid_de()
    n.lines["s_max_pu"] = 0.7
    # PyPSA renames a line whose name clashes with a bus to `<name>-Line` on load.
    relieved = n.lines.index.str.removesuffix("-Line").isin(_RELIEVED_LINES)
    if relieved.sum() != len(_RELIEVED_LINES):
        msg = "scigrid-de example no longer has the lines the tutorial relieves"
        raise RuntimeError(msg)
    n.lines.loc[relieved, "s_nom"] = _RELIEVED_S_NOM
    status, condition = n.optimize(solver_name="highs")
    if status != "ok":
        msg = f"scigrid-de optimize did not solve: {status} ({condition})"
        raise RuntimeError(msg)
    for column in _FLOAT_BUS_COLUMNS:
        n.buses[column] = pd.to_numeric(n.buses[column], errors="coerce")
    n.name = "SciGRID Germany"
    n.export_to_netcdf(OUT)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")  # noqa: T201


if __name__ == "__main__":
    main()
