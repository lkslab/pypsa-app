"""Builders for the synthetic corpus entries that no model produces.

Each returns a solved `pypsa.Network`; `scripts/build_chart_corpus.py` exports it
and converts the export like any other source.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pypsa

from tests.helpers.networks import solved


def single_bus() -> pypsa.Network:
    """The simplest dispatch case: three generators and one load on one bus.

    Two days at hourly resolution, a gas plant, a wind and a solar generator with
    smooth availability curves, and one load with a day-night shape. Every
    carrier is declared with a colour, the bus has a country and a position, and
    no component shares a name with a carrier (a record needs that), so nothing
    is irregular: a plot that fails here fails on its own logic.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=48, freq="h"))
    hours = np.arange(48)
    n.add("Carrier", "AC", color="#4a4a4a", nice_name="Electricity")
    n.add("Carrier", "gas", color="#e05b09", nice_name="Gas turbine", co2_emissions=0.2)
    n.add("Carrier", "wind", color="#235ebc", nice_name="Onshore wind")
    n.add("Carrier", "solar", color="#f9d002", nice_name="Solar PV")
    n.add("Carrier", "load", color="#9e9e9e", nice_name="Demand")
    n.add("Bus", "bus", carrier="AC", country="DE", x=10.0, y=51.0, v_nom=380.0)
    n.add(
        "Generator",
        "gas plant",
        bus="bus",
        carrier="gas",
        p_nom=100.0,
        marginal_cost=60.0,
    )
    n.add(
        "Generator",
        "wind farm",
        bus="bus",
        carrier="wind",
        p_nom=80.0,
        marginal_cost=0.1,
        p_max_pu=0.45 + 0.4 * np.sin(2 * np.pi * (hours + 6) / 36),
    )
    n.add(
        "Generator",
        "solar park",
        bus="bus",
        carrier="solar",
        p_nom=60.0,
        p_max_pu=np.clip(np.sin(np.pi * (hours % 24 - 6) / 12), 0, None),
    )
    n.add(
        "Load",
        "demand",
        bus="bus",
        carrier="load",
        p_set=70.0 + 20.0 * np.sin(2 * np.pi * (hours % 24 - 9) / 24),
    )
    return solved(n)
