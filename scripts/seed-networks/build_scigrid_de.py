"""Regenerate `scigrid-de.nc` beside this file, the solved SciGRID-DE example."""

from pathlib import Path

import pandas as pd
import pypsa

OUT = Path(__file__).parent / "scigrid-de.nc"

# Lines that leave the dispatch infeasible unless relieved, per the PyPSA tutorial.
_RELIEVED_LINES = ["316", "527", "602"]
_RELIEVED_S_NOM = 1715.0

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
    # PyPSA's record import needs one dtype per attribute name across components.
    for column in _FLOAT_BUS_COLUMNS:
        n.buses[column] = pd.to_numeric(n.buses[column], errors="coerce")
    n.name = "SciGRID Germany"
    n.export_to_netcdf(OUT)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")  # noqa: T201


if __name__ == "__main__":
    main()
