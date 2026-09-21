"""Regenerate the solved SciGRID-DE seed network.

Produces `scigrid-de.nc`, the German example network the preview seed imports.
Source is PyPSA's `scigrid_de` example; the three-line capacity bump and the
0.7 contingency headroom are the standard scigrid LOPF tutorial fix that makes
the network feasible. Solved once with HiGHS and committed, so deploys import a
static file rather than re-solving. Run from the repo root: `uv run python
scripts/build_scigrid_de.py`.

The example names buses, lines and loads with bare integers, so the same name
is claimed by several component types. The app's datarecord store rejects that
(`UnsupportedRecordError`), so `uniquify_component_names` prefixes every non-bus
component by type before export.
"""

from pathlib import Path

import pypsa

OUT = Path(__file__).parent / "seed-networks" / "scigrid-de.nc"

# Lines that otherwise leave the dispatch infeasible, per the PyPSA tutorial.
_RELIEVED_LINES = ["316", "527", "602"]
_RELIEVED_S_NOM = 1715.0


def uniquify_component_names(n: pypsa.Network) -> None:
    """Prefix every non-bus component name by type so names are globally unique.

    Buses keep their names, so bus references in other components stay valid.
    Required for the datarecord store, which forbids one name across types.
    Reference targets (buses, carriers, standard line/transformer types) keep
    their names so the components pointing at them stay valid.
    """
    targets = {"Bus", "Carrier", "SubNetwork", "LineType", "TransformerType"}
    for c in list(n.iterate_components()):
        if c.name in targets:
            continue
        mapping = {i: f"{c.name.lower()}_{i}" for i in c.df.index}
        c.df.rename(index=mapping, inplace=True)
        for frame in c.pnl.values():
            frame.rename(columns=mapping, inplace=True)


def main() -> None:
    n = pypsa.examples.scigrid_de()
    n.lines["s_max_pu"] = 0.7
    n.lines.loc[_RELIEVED_LINES, "s_nom"] = _RELIEVED_S_NOM
    status, condition = n.optimize(solver_name="highs")
    if status != "ok":
        msg = f"scigrid-de optimize did not solve: {status} ({condition})"
        raise RuntimeError(msg)
    uniquify_component_names(n)
    n.name = "SciGRID Germany"
    n.export_to_netcdf(OUT)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")  # noqa: T201


if __name__ == "__main__":
    main()
