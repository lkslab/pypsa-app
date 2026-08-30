"""Build the tiny PyPSA network the browser journeys upload.

Run once by hand and commit the result. Nothing regenerates it automatically:

    uv run python scripts/make_e2e_network.py

The network is deliberately minimal (three buses, two generators, one load,
three snapshots), so the committed file stays a few kilobytes and the import
task the e2e suite polls finishes in well under a second. Coordinates and
carriers are set anyway, because the workspace renders the network on a map and
an empty one would tell a passing journey nothing.

The journey renames the network through the API after importing it, so the name
written here is only what an unrenamed copy would show.
"""

import logging
from pathlib import Path

import pandas as pd
import pypsa

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Next to the specs that upload it, not under tests/, because this is e2e fixture data.
OUTPUT = Path(__file__).resolve().parent.parent / "e2e" / "fixtures" / "network.nc"

# Three hours is enough for the tables view to show a time series and short
# enough that every per-snapshot array stays a handful of floats.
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


def main() -> None:
    """Write the fixture, replacing any earlier copy."""
    n = build()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.unlink(missing_ok=True)
    n.export_to_netcdf(OUTPUT)
    logger.info("wrote %s (%d bytes)", OUTPUT, OUTPUT.stat().st_size)


if __name__ == "__main__":
    main()
