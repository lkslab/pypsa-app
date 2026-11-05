"""Shared network builders for the map source tests."""

from __future__ import annotations

import pandas as pd
import pypsa


def _catalog_network() -> pypsa.Network:
    """A small network exercising every source-spec shape the catalog needs.

    `Bus.country` is a custom column the pypsa registry has no entry for
    (mirroring `ac_dc_meshed`'s `Bus.country`): frame-only, absent from the
    manifest. `Generator.efficiency` is connection-scoped (`bus="connection"`
    in the registry, since it is a per-port attribute) and time-varying.
    `Generator.p_nom` is an ordinary static attribute, `Generator.p_max_pu`
    is time-varying but component-scoped.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", ["b0", "b1"])
    n.buses["country"] = ["DE", "FR"]
    n.add("Line", "l0", bus0="b0", bus1="b1", x=0.1, r=0.01, s_nom=100.0)
    n.add("Load", "load0", bus="b1", p_set=1.0)
    n.add(
        "Generator",
        "g0",
        bus="b0",
        p_nom=10.0,
        marginal_cost=1.0,
        efficiency=0.9,
    )
    return n


def _dispatch_network() -> pypsa.Network:
    """Two AC buses, a line and a controllable link between them.

    `b0` carries a load its own generator cannot cover on its own, so the
    optimizer routes power such that `Bus.p` at `b0` comes out negative -
    exercising the long-source MIN scan `signed` reads from. `lk0`'s
    `p_min_pu` is pinned to -1 (a static override, not a snapshot series): the
    manifest default for `Link.p_min_pu` is 0.0, not negative, so this is a
    genuinely negative *value* row in the record's `input_p_min_pu` long view,
    not the default-negative branch (that one is covered directly against
    `_static_entry`, isolated from any MIN scan).
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas", "wind"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Line", "l0", bus0="b0", bus1="b1", x=0.1, r=0.01, s_nom=100.0)
    n.add(
        "Link",
        "lk0",
        bus0="b1",
        bus1="b0",
        p_nom=50.0,
        p_min_pu=-1.0,
        carrier="wind",
    )
    n.add("Generator", "g0", bus="b0", p_nom=2.0, marginal_cost=10.0, carrier="gas")
    n.add("Generator", "g1", bus="b1", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("Load", "load0", bus="b0", p_set=10.0)
    return n
