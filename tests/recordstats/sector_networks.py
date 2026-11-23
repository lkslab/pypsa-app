"""A small coupled-sector network for the compare fixtures.

One builder, `sector_network`, gives an unsolved network that couples
electricity, heat, hydrogen, gas and a CO2 atmosphere. The CO2 price enters the
marginal cost of every gas-burning link, so a sweep over prices shifts the
solution from gas towards renewables, storage and hydrogen.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pypsa

CO2_PRICES = (0, 50, 150, 400)
HORIZONS = (2030, 2040, 2050)
PATHWAY_PRICES = (100, 250, 500)

SNAPSHOTS = 56  # one week at three hours
HOURS_PER_YEAR = 8760
GAS_PRICE = 25.0
GAS_TONNES = 0.2  # t CO2 per MWh of gas
# Capital costs relative to the first horizon.
CAPITAL_FACTOR = {2030: 1.0, 2040: 0.75, 2050: 0.55}

# carrier -> tonnes of CO2 per MWh of the carrier's fuel
CARRIERS = {
    "AC": 0.0,
    "heat": 0.0,
    "H2": 0.0,
    "gas": GAS_TONNES,
    "co2": 0.0,
    "onwind": 0.0,
    "solar": 0.0,
    "nuclear": 0.0,
    "battery": 0.0,
    "battery charger": 0.0,
    "battery discharger": 0.0,
    "heat pump": 0.0,
    "gas boiler": 0.0,
    "resistive heater": 0.0,
    "OCGT": 0.0,
    "CCGT": 0.0,
    "electrolysis": 0.0,
    "H2 store": 0.0,
    "H2 turbine": 0.0,
}


def sector_network(co2_price: float, horizon: int | None = None) -> pypsa.Network:
    """An unsolved sector-coupled network at one CO2 price.

    With a `horizon` the snapshots lie in that year, capital costs fall with the
    horizon and `n.meta["planning_horizons"]` records it.
    """
    year = horizon or 2030
    cap = CAPITAL_FACTOR[horizon] if horizon else 1.0
    n = pypsa.Network()
    n.set_snapshots(
        pd.date_range(f"{year}-01-01", periods=SNAPSHOTS, freq="3h", name="snapshot")
    )
    n.snapshot_weightings.loc[:, :] = HOURS_PER_YEAR / SNAPSHOTS
    if horizon is not None:
        n.meta["planning_horizons"] = horizon
    n.meta["co2_price"] = co2_price

    for carrier, emissions in CARRIERS.items():
        n.add("Carrier", carrier, co2_emissions=emissions)

    for bus in ("elec north", "elec south"):
        n.add("Bus", bus, carrier="AC")
    n.add("Bus", "heat node", carrier="heat")
    n.add("Bus", "H2 node", carrier="H2")
    n.add("Bus", "gas node", carrier="gas")
    n.add("Bus", "co2 atmosphere", carrier="co2")
    n.add(
        "Line",
        "north-south",
        bus0="elec north",
        bus1="elec south",
        x=0.1,
        r=0.01,
        s_nom=60.0,
        s_nom_extendable=True,
        capital_cost=2000.0 * cap,
    )

    t = np.arange(SNAPSHOTS)
    wind = pd.Series(0.35 + 0.3 * np.sin(2 * np.pi * t / 17 + 1.0), n.snapshots)
    sun = pd.Series(
        np.clip(np.sin(2 * np.pi * (t - 2) / 8), 0, None) * 0.8, n.snapshots
    )
    for bus, shift in (("elec north", 0.0), ("elec south", 0.5)):
        n.add(
            "Generator",
            f"onwind {bus}",
            bus=bus,
            carrier="onwind",
            p_nom_extendable=True,
            capital_cost=110_000.0 * cap,
            marginal_cost=1.0,
            p_max_pu=(wind + 0.1 * shift * np.cos(t / 5)).clip(0.02, 1.0),
        )
        n.add(
            "Generator",
            f"solar {bus}",
            bus=bus,
            carrier="solar",
            p_nom_extendable=True,
            capital_cost=50_000.0 * cap,
            marginal_cost=0.5,
            p_max_pu=sun.shift(int(shift * 4), fill_value=0.0),
        )
    n.add(
        "Generator",
        "nuclear plant",
        bus="elec north",
        carrier="nuclear",
        p_nom=15.0,
        p_max_pu=0.9,
        marginal_cost=8.0,
    )
    n.add(
        "Generator",
        "gas supply",
        bus="gas node",
        carrier="gas",
        p_nom=1e4,
        marginal_cost=GAS_PRICE,
    )

    # Battery.
    # A Store needs its own bus; it is a DC-side bus carried as AC.
    n.add("Bus", "battery bus", carrier="AC")
    n.add(
        "Store",
        "battery store",
        bus="battery bus",
        carrier="battery",
        e_nom_extendable=True,
        e_cyclic=True,
        capital_cost=2_500.0 * cap,
    )
    n.add(
        "Link",
        "battery charge",
        bus0="elec south",
        bus1="battery bus",
        carrier="battery charger",
        p_nom_extendable=True,
        efficiency=0.95,
        capital_cost=8_000.0 * cap,
    )
    n.add(
        "Link",
        "battery discharge",
        bus0="battery bus",
        bus1="elec south",
        carrier="battery discharger",
        p_nom_extendable=True,
        efficiency=0.95,
    )

    # Heat.
    n.add(
        "Link",
        "heat pump unit",
        bus0="elec south",
        bus1="heat node",
        carrier="heat pump",
        p_nom_extendable=True,
        efficiency=3.0,
        capital_cost=30_000.0 * cap,
    )
    n.add(
        "Link",
        "resistive heating",
        bus0="elec south",
        bus1="heat node",
        carrier="resistive heater",
        p_nom_extendable=True,
        efficiency=0.99,
        capital_cost=5_000.0 * cap,
    )

    # Gas-burning links: tonnes per MWh of gas leave through bus2.
    def gas_link(name: str, bus1: str, efficiency: float, capital_cost: float) -> None:
        n.add(
            "Link",
            f"{name} unit",
            bus0="gas node",
            bus1=bus1,
            bus2="co2 atmosphere",
            carrier=name,
            p_nom_extendable=True,
            efficiency=efficiency,
            efficiency2=GAS_TONNES,
            marginal_cost=co2_price * GAS_TONNES,
            capital_cost=capital_cost * cap,
        )

    gas_link("gas boiler", "heat node", 0.9, 10_000.0)
    gas_link("OCGT", "elec south", 0.4, 35_000.0)
    gas_link("CCGT", "elec north", 0.58, 80_000.0)
    n.add(
        "Store",
        "co2 sink",
        bus="co2 atmosphere",
        carrier="co2",
        e_nom=1e9,
        e_cyclic=False,
    )

    # Hydrogen.
    n.add(
        "Link",
        "electrolyser",
        bus0="elec north",
        bus1="H2 node",
        carrier="electrolysis",
        p_nom_extendable=True,
        efficiency=0.7,
        capital_cost=18_000.0 * cap,
    )
    n.add(
        "Store",
        "H2 tank",
        bus="H2 node",
        carrier="H2 store",
        e_nom_extendable=True,
        e_cyclic=True,
        capital_cost=250.0 * cap,
    )
    n.add(
        "Link",
        "H2 turbine unit",
        bus0="H2 node",
        bus1="elec south",
        carrier="H2 turbine",
        p_nom_extendable=True,
        efficiency=0.5,
        capital_cost=12_000.0 * cap,
    )

    n.add(
        "Load",
        "electricity north",
        bus="elec north",
        p_set=40.0 + 12.0 * np.sin(2 * np.pi * t / 8 - 1.5),
    )
    n.add(
        "Load",
        "electricity south",
        bus="elec south",
        p_set=55.0 + 15.0 * np.sin(2 * np.pi * t / 8 - 1.0),
    )
    n.add(
        "Load",
        "heat demand",
        bus="heat node",
        p_set=45.0 + 15.0 * np.sin(2 * np.pi * t / 56 + 3.0),
    )
    return n
