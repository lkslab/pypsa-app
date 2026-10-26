"""A small sector-coupled network solved under several CO2 prices: the
scenario set the comparison charts are drawn over.

Two electricity buses (DE, FR) joined by a line and a DC link, a district
heat bus, a hydrogen bus, a gas bus and a CO2 atmosphere bus. Wind, solar,
batteries, heat pumps, gas boilers, gas turbines, electrolysis and hydrogen
storage are all extendable; gas is unlimited, so every price solves. A week
at three hours stands for a year: the snapshot weightings scale it, so the
annualised capital costs and the energy read like a year's.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pypsa

from tests.helpers.networks import solved

# The CO2 prices of the ten-scenario set, in EUR per tonne.
CO2_PRICES = (0, 25, 50, 75, 100, 150, 200, 250, 300, 400)
# The horizons of the pathway set, with the price each year sees.
HORIZONS = ((2030, 80), (2040, 200), (2050, 400))

_HOURS = 3
_STEPS = 56
_GAS_CO2 = 0.2  # t per MWh of gas burnt

_CARRIERS = {
    "AC": ("#4a4a4a", "Electricity"),
    "DC": ("#8a1caf", "DC link"),
    "onwind": ("#235ebc", "Onshore wind"),
    "solar": ("#f9d002", "Solar PV"),
    "nuclear": ("#ff8c00", "Nuclear"),
    "OCGT": ("#e0986c", "Open-cycle gas"),
    "gas": ("#e05b09", "Gas"),
    "urban central heat": ("#cc1f1f", "District heat"),
    "urban central gas boiler": ("#db6a25", "Gas boiler"),
    "urban central air heat pump": ("#2fb537", "Air heat pump"),
    "H2": ("#bf13a0", "Hydrogen"),
    "H2 Electrolysis": ("#ff29d9", "Electrolysis"),
    "H2 Store": ("#bf13a0", "Hydrogen storage"),
    "H2 for industry": ("#cd4f41", "Hydrogen for industry"),
    "battery": ("#ace37f", "Battery"),
    "co2": ("#f29dae", "CO2"),
    "electricity": ("#110d63", "Electricity demand"),
    "heat": ("#cc1f1f", "Heat demand"),
}


def sector_scenario(co2_price: float, horizon: int | None = None) -> pypsa.Network:
    """The network solved with every tonne of CO2 burnt costing `co2_price`;
    `horizon` stamps `n.meta` the way pypsa-eur names a run's year."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-06", periods=_STEPS, freq=f"{_HOURS}h"))
    weight = 8760 / _STEPS
    n.snapshot_weightings.loc[:, :] = weight
    hours = np.arange(_STEPS) * _HOURS
    day = np.sin(2 * np.pi * (hours % 24 - 6) / 24)
    for name, (color, nice) in _CARRIERS.items():
        n.add("Carrier", name, color=color, nice_name=nice)
    n.c.carriers.static.loc["co2", "co2_emissions"] = 0.0
    if horizon is not None:
        n.meta = {"wildcards": {"planning_horizons": str(horizon)}}

    n.add("Bus", "DE0", carrier="AC", unit="MWh", country="DE", x=10.0, y=51.0)
    n.add("Bus", "FR0", carrier="AC", unit="MWh", country="FR", x=2.5, y=47.0)
    n.add(
        "Bus",
        "DE0 heat",
        carrier="urban central heat",
        unit="MWh_th",
        country="DE",
        x=10.0,
        y=51.0,
    )
    n.add("Bus", "DE0 H2", carrier="H2", unit="MWh_LHV", country="DE", x=10.0, y=51.0)
    n.add("Bus", "DE0 gas", carrier="gas", unit="MWh_LHV", country="DE", x=10.0, y=51.0)
    n.add("Bus", "co2 atmosphere", carrier="co2", unit="t_co2")

    wind = np.clip(0.45 + 0.35 * np.sin(2 * np.pi * hours / 70), 0.02, 1)
    sun = np.clip(day, 0, None)
    n.add(
        "Generator",
        "DE0 onwind",
        bus="DE0",
        carrier="onwind",
        p_nom_extendable=True,
        capital_cost=110_000,
        marginal_cost=0.5,
        p_max_pu=wind,
    )
    n.add(
        "Generator",
        "FR0 onwind",
        bus="FR0",
        carrier="onwind",
        p_nom_extendable=True,
        capital_cost=115_000,
        marginal_cost=0.5,
        p_max_pu=np.roll(wind, 7),
    )
    n.add(
        "Generator",
        "DE0 solar",
        bus="DE0",
        carrier="solar",
        p_nom_extendable=True,
        capital_cost=45_000,
        p_max_pu=0.8 * sun,
    )
    n.add(
        "Generator",
        "FR0 solar",
        bus="FR0",
        carrier="solar",
        p_nom_extendable=True,
        capital_cost=42_000,
        p_max_pu=0.95 * sun,
    )
    n.add(
        "Generator",
        "FR0 nuclear",
        bus="FR0",
        carrier="nuclear",
        p_nom=12_000,
        marginal_cost=12.0,
        p_min_pu=0.3,
    )
    n.add(
        "Generator",
        "DE0 gas supply",
        bus="DE0 gas",
        carrier="gas",
        p_nom=1e6,
        marginal_cost=28.0,
    )

    n.add(
        "Link",
        "DE0 OCGT",
        bus0="DE0 gas",
        bus1="DE0",
        bus2="co2 atmosphere",
        carrier="OCGT",
        efficiency=0.42,
        efficiency2=_GAS_CO2,
        p_nom_extendable=True,
        capital_cost=47_000,
        marginal_cost=_GAS_CO2 * co2_price,
    )
    n.add(
        "Link",
        "DE0 urban central gas boiler",
        bus0="DE0 gas",
        bus1="DE0 heat",
        bus2="co2 atmosphere",
        carrier="urban central gas boiler",
        efficiency=0.92,
        efficiency2=_GAS_CO2,
        p_nom_extendable=True,
        capital_cost=6_000,
        marginal_cost=_GAS_CO2 * co2_price,
    )
    n.add(
        "Link",
        "DE0 urban central air heat pump",
        bus0="DE0",
        bus1="DE0 heat",
        carrier="urban central air heat pump",
        efficiency=3.0,
        p_nom_extendable=True,
        capital_cost=75_000,
    )
    n.add(
        "Link",
        "DE0 H2 Electrolysis",
        bus0="DE0",
        bus1="DE0 H2",
        carrier="H2 Electrolysis",
        efficiency=0.68,
        p_nom_extendable=True,
        capital_cost=55_000,
    )
    n.add(
        "Link",
        "DE0-FR0 DC",
        bus0="DE0",
        bus1="FR0",
        carrier="DC",
        p_min_pu=-1,
        p_nom_extendable=True,
        capital_cost=25_000,
    )
    n.add(
        "Line",
        "DE0-FR0",
        bus0="DE0",
        bus1="FR0",
        carrier="AC",
        s_nom=3_000,
        x=0.1,
        r=0.01,
    )

    n.add(
        "StorageUnit",
        "DE0 battery",
        bus="DE0",
        carrier="battery",
        p_nom_extendable=True,
        max_hours=4,
        capital_cost=70_000,
        efficiency_store=0.95,
        efficiency_dispatch=0.95,
        cyclic_state_of_charge=True,
    )
    n.add(
        "Store",
        "DE0 H2 Store",
        bus="DE0 H2",
        carrier="H2 Store",
        e_nom_extendable=True,
        e_cyclic=True,
        capital_cost=600,
    )
    n.add(
        "Store",
        "co2 atmosphere sink",
        bus="co2 atmosphere",
        carrier="co2",
        e_nom_extendable=True,
    )

    n.add(
        "Load",
        "DE0 electricity load",
        bus="DE0",
        carrier="electricity",
        p_set=42_000 + 9_000 * day,
    )
    n.add(
        "Load",
        "FR0 electricity load",
        bus="FR0",
        carrier="electricity",
        p_set=36_000 + 7_000 * day,
    )
    n.add(
        "Load",
        "DE0 heat load",
        bus="DE0 heat",
        carrier="heat",
        p_set=24_000 - 6_000 * day,
    )
    n.add(
        "Load",
        "DE0 H2 for industry load",
        bus="DE0 H2",
        carrier="H2 for industry",
        p_set=4_000.0,
    )
    return solved(n)
