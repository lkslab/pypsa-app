"""Regenerate `network.nc` and `network-solved.nc`, the networks e2e journeys upload."""

import logging
from pathlib import Path

import pandas as pd
import pypsa

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

OUTPUT = Path(__file__).parent / "network.nc"
# The same network after a solve, for journeys whose Results board needs figures.
SOLVED_OUTPUT = Path(__file__).parent / "network-solved.nc"

# Kept minimal so the committed file stays a few kilobytes and the import finishes fast.
SNAPSHOTS = pd.date_range("2030-01-01", periods=3, freq="h")


def build() -> pypsa.Network:
    """Assemble the fixture network."""
    n = pypsa.Network()
    n.name = "e2e fixture network"
    n.set_snapshots(SNAPSHOTS)

    n.add("Carrier", "wind", color="#4682b4", nice_name="Wind")
    n.add("Carrier", "gas", color="#b8860b", nice_name="Gas")

    # Roughly Hamburg, Berlin and Munich, so the map has somewhere to fly to.
    n.add("Bus", "north", x=10.0, y=53.6, v_nom=380.0, country="DE")
    n.add("Bus", "east", x=13.4, y=52.5, v_nom=380.0, country="DE")
    n.add("Bus", "south", x=11.6, y=48.1, v_nom=380.0, country="DE")

    n.add("Line", "north-east", bus0="north", bus1="east", x=0.1, s_nom=500.0)
    n.add("Line", "east-south", bus0="east", bus1="south", x=0.2, s_nom=500.0)

    n.add(
        "Generator",
        "north wind",
        bus="north",
        carrier="wind",
        p_nom=300.0,
        marginal_cost=0.0,
        p_max_pu=[0.8, 0.5, 0.9],
    )
    n.add(
        "Generator",
        "south gas",
        bus="south",
        carrier="gas",
        p_nom=400.0,
        marginal_cost=50.0,
    )

    n.add("Load", "east demand", bus="east", p_set=[250.0, 300.0, 275.0])
    return n


def write(n: pypsa.Network, output: Path) -> None:
    """Write `n` to `output`, replacing any earlier copy."""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    n.export_to_netcdf(output)
    logger.info("wrote %s (%d bytes)", output, output.stat().st_size)


def main() -> None:
    """Write the unsolved and the solved fixture."""
    n = build()
    write(n, OUTPUT)
    # The solve stamps lines with carrier AC, and a record refuses an undeclared carrier.
    n.add("Carrier", "AC")
    n.optimize(solver_name="highs")
    write(n, SOLVED_OUTPUT)


if __name__ == "__main__":
    main()
