"""Build the solved PyPSA network the plot card QA harness renders against.

Run once by hand and commit both outputs:

    uv run python scripts/build_plot_fixture.py

Writes tests/fixtures/plots/results/baseline/networks/eur_mini.nc (a small
solved network with pypsa-eur naming: 3 AC buses in GB, a battery Store, an
H2 subsystem, two AC lines and a DC link) and
tests/fixtures/plots/resources/regions_onshore_base_s_3.geojson (one
polygon per AC bus, matching lib.onshore_regions' upward walk from the .nc:
the first parent holding resources/ is tests/fixtures/plots/, exactly the
project workdir layout).

Deterministic: renewable and load profiles come from a fixed-seed RNG, so
re-running this script reproduces the same committed file byte-for-byte
(modulo the solver's own float rounding).
"""

import json
import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pypsa

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "plots"
NETWORK_OUT = ROOT / "results" / "baseline" / "networks" / "eur_mini.nc"
REGIONS_OUT = ROOT / "resources" / "regions_onshore_base_s_3.geojson"

SEED = 20260904
SNAPSHOTS = pd.date_range("2013-01-01", periods=168, freq="h")

# Roughly Great Britain, so a future map card has somewhere to draw.
BUSES: dict[str, tuple[float, float]] = {
    "GB0 0": (-3.0, 54.0),
    "GB0 1": (-1.5, 53.0),
    "GB0 2": (-2.5, 51.5),
}

# carrier -> (co2_emissions tCO2/MWh_th, nice_name)
CARRIERS: dict[str, tuple[float, str]] = {
    "AC": (0.0, "AC"),
    "DC": (0.0, "DC"),
    "onwind": (0.0, "Onshore Wind"),
    "offwind-ac": (0.0, "Offshore Wind (AC)"),
    "solar": (0.0, "Solar"),
    "ror": (0.0, "Run of River"),
    "nuclear": (0.0, "Nuclear"),
    "CCGT": (0.2, "Combined-Cycle Gas"),
    "OCGT": (0.2, "Open-Cycle Gas"),
    "battery": (0.0, "Battery Storage"),
    "battery charger": (0.0, "Battery Charging"),
    "battery discharger": (0.0, "Battery Discharging"),
    "H2": (0.0, "Hydrogen"),
    "H2 Store": (0.0, "Hydrogen Storage"),
    "H2 Electrolysis": (0.0, "Electrolysis"),
    "H2 Fuel Cell": (0.0, "Hydrogen Fuel Cell"),
    "electricity": (0.0, "Electricity"),
}


def _profile(rng: np.random.Generator, base: float, amplitude: float) -> pd.Series:
    """A deterministic, bounded [0, 1]-ish daily-cycle profile plus noise."""
    hours = np.arange(len(SNAPSHOTS))
    daily = np.sin(2 * np.pi * (hours % 24) / 24 - np.pi / 2)
    noise = rng.normal(0, 0.08, size=len(SNAPSHOTS))
    values = base + amplitude * daily + noise
    return pd.Series(np.clip(values, 0.01, 1.0), index=SNAPSHOTS)


def build() -> pypsa.Network:
    """Assemble the unsolved fixture network."""
    rng = np.random.default_rng(SEED)
    n = pypsa.Network()
    n.meta = {"name": "eur_mini"}
    n.set_snapshots(SNAPSHOTS)
    n.snapshot_weightings[:] = 1.0

    for carrier, (co2, nice_name) in CARRIERS.items():
        n.add("Carrier", carrier, co2_emissions=co2, nice_name=nice_name)

    for bus, (x, y) in BUSES.items():
        n.add("Bus", bus, carrier="AC", x=x, y=y, v_nom=380.0, country="GB")

    n.add(
        "Line",
        "GB0 0 -- GB0 1",
        bus0="GB0 0",
        bus1="GB0 1",
        x=0.1,
        r=0.01,
        s_nom=1000.0,
    )
    n.add(
        "Line",
        "GB0 1 -- GB0 2",
        bus0="GB0 1",
        bus1="GB0 2",
        x=0.1,
        r=0.01,
        s_nom=1000.0,
    )
    n.add(
        "Link",
        "GB0 0 -- GB0 2 DC",
        bus0="GB0 0",
        bus1="GB0 2",
        carrier="DC",
        p_nom=500.0,
        p_min_pu=-1.0,
        efficiency=1.0,
    )

    # p_nom_min on the extendable techs guarantees each carrier a positive
    # optimised capacity regardless of relative cost, so capacity_gw's
    # pinned numbers exercise every carrier this fixture claims to have
    n.add(
        "Generator",
        "GB0 0 onwind",
        bus="GB0 0",
        carrier="onwind",
        p_nom_extendable=True,
        p_nom_min=20.0,
        capital_cost=4e4,
        marginal_cost=0.02,
        p_max_pu=_profile(rng, 0.35, 0.2),
    )
    n.add(
        "Generator",
        "GB0 0 CCGT",
        bus="GB0 0",
        carrier="CCGT",
        p_nom=100.0,
        efficiency=0.5,
        marginal_cost=40.0,
    )
    n.add(
        "Generator",
        "GB0 1 offwind-ac",
        bus="GB0 1",
        carrier="offwind-ac",
        p_nom_extendable=True,
        p_nom_min=20.0,
        capital_cost=6e4,
        marginal_cost=0.02,
        p_max_pu=_profile(rng, 0.45, 0.15),
    )
    n.add(
        "Generator",
        "GB0 1 nuclear",
        bus="GB0 1",
        carrier="nuclear",
        p_nom=120.0,
        efficiency=0.33,
        marginal_cost=5.0,
    )
    n.add(
        "Generator",
        "GB0 1 OCGT",
        bus="GB0 1",
        carrier="OCGT",
        p_nom=60.0,
        efficiency=0.35,
        marginal_cost=90.0,
    )
    n.add(
        "Generator",
        "GB0 2 solar",
        bus="GB0 2",
        carrier="solar",
        p_nom_extendable=True,
        p_nom_min=20.0,
        capital_cost=2.5e4,
        marginal_cost=0.01,
        p_max_pu=_profile(rng, 0.25, 0.25),
    )
    n.add(
        "Generator",
        "GB0 2 ror",
        bus="GB0 2",
        carrier="ror",
        p_nom=40.0,
        marginal_cost=1.0,
        p_max_pu=_profile(rng, 0.5, 0.1),
    )

    # battery: Store + charger/discharger Links, never a StorageUnit --
    # capacity_gw only reads generators/storage_units, so this deliberately
    # stays out of the capacity_mix reading, matching real pypsa-eur models
    n.add(
        "Bus",
        "GB0 0 battery",
        carrier="battery",
        x=BUSES["GB0 0"][0],
        y=BUSES["GB0 0"][1],
    )
    n.add(
        "Store",
        "GB0 0 battery",
        bus="GB0 0 battery",
        carrier="battery",
        e_nom=100.0,
        e_cyclic=True,
    )
    n.add(
        "Link",
        "GB0 0 battery charger",
        bus0="GB0 0",
        bus1="GB0 0 battery",
        carrier="battery charger",
        p_nom=50.0,
        efficiency=0.95,
    )
    n.add(
        "Link",
        "GB0 0 battery discharger",
        bus0="GB0 0 battery",
        bus1="GB0 0",
        carrier="battery discharger",
        p_nom=50.0,
        efficiency=0.95,
    )

    # H2: Electrolysis + Fuel Cell links (extendable) plus a fixed H2 Store
    n.add("Bus", "H2", carrier="H2", x=BUSES["GB0 1"][0], y=BUSES["GB0 1"][1])
    n.add(
        "Link",
        "H2 Electrolysis",
        bus0="GB0 1",
        bus1="H2",
        carrier="H2 Electrolysis",
        p_nom_extendable=True,
        p_nom_min=10.0,
        capital_cost=1e5,
        efficiency=0.7,
    )
    n.add(
        "Link",
        "H2 Fuel Cell",
        bus0="H2",
        bus1="GB0 1",
        carrier="H2 Fuel Cell",
        p_nom_extendable=True,
        p_nom_min=10.0,
        capital_cost=1.5e5,
        efficiency=0.5,
    )
    n.add("Store", "H2 Store", bus="H2", carrier="H2 Store", e_nom=200.0, e_cyclic=True)

    for bus in BUSES:
        base = {"GB0 0": 120.0, "GB0 1": 160.0, "GB0 2": 90.0}[bus]
        profile = _profile(rng, 0.7, 0.25) * base / 0.7
        n.add("Load", f"{bus} load", bus=bus, carrier="electricity", p_set=profile)

    return n


def add_co2_limit(n: pypsa.Network, factor: float = 0.8) -> None:
    """A CO2 GlobalConstraint capped at `factor` times the unconstrained
    dispatch's emissions -- binding enough to give the constraint a live
    (non-zero) dual, loose enough to stay feasible."""
    n.optimize(solver_name="highs")
    gas = n.generators[n.generators.carrier.isin(["CCGT", "OCGT"])]
    emissions = 0.0
    for name, row in gas.iterrows():
        co2 = n.carriers.loc[row["carrier"], "co2_emissions"]
        fuel = n.generators_t.p[name] / row["efficiency"]
        emissions += float((fuel * n.snapshot_weightings.objective).sum()) * co2
    n.add(
        "GlobalConstraint",
        "CO2Limit",
        type="primary_energy",
        carrier_attribute="co2_emissions",
        sense="<=",
        constant=emissions * factor,
    )


def build_regions() -> dict[str, Any]:
    """One square polygon per AC bus, named to match lib.onshore_regions'
    feature-name matching."""
    features = []
    for bus, (x, y) in BUSES.items():
        d = 0.3
        ring = [
            [x - d, y - d],
            [x + d, y - d],
            [x + d, y + d],
            [x - d, y + d],
            [x - d, y - d],
        ]
        features.append(
            {
                "type": "Feature",
                "properties": {"name": bus},
                "geometry": {"type": "Polygon", "coordinates": [ring]},
            }
        )
    return {"type": "FeatureCollection", "features": features}


def main() -> None:
    """Solve the fixture and write both committed artifacts."""
    n = build()
    add_co2_limit(n)
    status, condition = n.optimize(solver_name="highs")
    if status != "ok":
        msg = f"fixture did not solve: {status}/{condition}"
        raise RuntimeError(msg)

    NETWORK_OUT.parent.mkdir(parents=True, exist_ok=True)
    NETWORK_OUT.unlink(missing_ok=True)
    n.export_to_netcdf(NETWORK_OUT)
    logger.info("wrote %s (%d bytes)", NETWORK_OUT, NETWORK_OUT.stat().st_size)

    REGIONS_OUT.parent.mkdir(parents=True, exist_ok=True)
    REGIONS_OUT.write_text(json.dumps(build_regions(), indent=1) + "\n")
    logger.info("wrote %s", REGIONS_OUT)


if __name__ == "__main__":
    main()
