"""The pypsa-only helpers the recordstats suite builds its records from."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlretrieve

import pandas as pd
import pypsa
import pypsa.examples
from datarecord import Workspace
from datarecord.tools.pypsa import PyPSA

_RECORD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def write_record_dir(n: pypsa.Network, dest: Path) -> None:
    """Write `n` as a record directory at `dest`, with no app stamp."""
    ws = Workspace()
    try:
        ws.write(PyPSA.to_datarecord(n, ws.con), uri=str(dest))
    finally:
        ws.close()


def timed_network() -> pypsa.Network:
    """An empty network on a timestamp axis, which the record format requires."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    return n


def exportable(n: pypsa.Network) -> pypsa.Network:
    """A copy of `n` that datarecord accepts, clashing names suffixed."""
    # pypsa refuses to copy a solved network that still holds its solver model.
    if n.is_solved and getattr(n, "_model", None) is not None:
        n.model.solver_model = None
    n = n.copy()
    owners: dict[str, list[str]] = {}
    for c in n.components:
        if c.name in {"Bus", "Carrier"}:
            continue
        for label in c.static.index:
            owners.setdefault(str(label), []).append(c.name)
    for c in n.components:
        renames = {
            label: f"{label} {c.name}"
            for label, types in owners.items()
            if len(types) > 1 and c.name in types
        }
        if renames:
            # Nothing references these types by name, and pypsa's own
            # `rename_component_names` fails on them.
            c.static = c.static.rename(index=renames)
            for attr, frame in c.dynamic.items():
                c.dynamic[attr] = frame.rename(columns=renames)
    for c in n.components:
        known = set(c.defaults.index)
        extra = [
            col
            for col in c.static.columns
            if col not in known and not _RECORD_NAME.match(str(col))
        ]
        if extra:
            c.static = c.static.drop(columns=extra)
    return n


def example_network(name: str) -> pypsa.Network:
    """`pypsa.examples.<name>()`, safe to call from concurrent xdist workers.

    Fetches into a temp file and renames it into place, since pypsa trusts any file at
    its cache path and a second worker could open a half-written one.
    """
    examples = pypsa.examples
    version = f"v{examples.__version_base__}"
    cache = examples._cache_root() / version / f"{name}.nc"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache.parent, suffix=".part")
        os.close(fd)
        try:
            try:
                urlretrieve(f"{examples._EXAMPLES_BASE_URL}/{version}/{name}.nc", tmp)
            except HTTPError as err:
                if err.code != 404:
                    raise
                urlretrieve(f"{examples._EXAMPLES_BASE_URL}/latest/{name}.nc", tmp)
            Path(tmp).replace(cache)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return getattr(examples, name)()


def dispatch_network(*, snapshots: pd.Index | None = None) -> pypsa.Network:
    """The phase-1 sited shape with 6 hourly snapshots to dispatch.

    Same buses and branches as `test_map_geo._sited_network`, with `x`/`r` on the
    AC branches so `optimize` can post-process them. `snapshots` defaults to 6 hourly
    snapshots from 2024-01-01, pass `pd.RangeIndex(6)` for an integer (positional) axis.
    """
    n = pypsa.Network()
    n.set_snapshots(
        snapshots
        if snapshots is not None
        else pd.date_range("2024-01-01", periods=6, freq="h")
    )
    n.add(
        "Carrier",
        [
            "AC",
            "H2",
            "AC line",
            "DC",
            "electrolysis",
            "threeport",
            "wind",
            "solar",
            "battery",
            "hydrogen storage",
            "H2 pipeline",
            "electricity demand",
            "hydrogen demand",
        ],
    )
    n.add("Bus", ["a0", "a1", "a2"], carrier="AC")
    n.add("Bus", ["h0", "h1"], carrier="H2")

    n.add(
        "Line",
        "line1",
        bus0="a0",
        bus1="a1",
        s_nom=100.0,
        carrier="AC line",
        x=0.1,
        r=0.01,
    )
    n.add("Transformer", "tr1", bus0="a1", bus1="a2", s_nom=50.0, x=0.1, r=0.01)
    n.add("Link", "dc1", bus0="a0", bus1="a2", carrier="DC", p_nom=20.0)
    n.add(
        "Link",
        "electro1",
        bus0="a0",
        bus1="h0",
        carrier="electrolysis",
        p_nom=10.0,
        efficiency=0.7,
    )
    n.add(
        "Link",
        "conv3",
        bus0="a0",
        bus1="a1",
        bus2="h0",
        carrier="threeport",
        p_nom=5.0,
        efficiency=0.5,
        efficiency2=0.3,
    )
    n.add("Link", "pipeline1", bus0="h0", bus1="h1", carrier="H2 pipeline", p_nom=12.0)

    n.add("Generator", "wind1", bus="a0", carrier="wind", p_nom=10.0, marginal_cost=1.0)
    n.add(
        "Generator",
        "solarX",
        bus="a1",
        carrier="solar",
        p_nom=5.0,
        active=False,
        marginal_cost=1.0,
    )
    n.add("StorageUnit", "batt1", bus="a2", carrier="battery", p_nom=15.0)
    n.add("Store", "store1", bus="h0", carrier="hydrogen storage", e_nom=8.0)

    n.add("Load", "load1", bus="a1", carrier="electricity demand", p_set=2.0)
    n.add(
        "Load",
        "load_a2",
        bus="a2",
        carrier="electricity demand",
        p_set=pd.Series([1.0, 2.0, 3.0, 2.0, 1.0, 2.0], index=n.snapshots),
    )
    n.add(
        "Load",
        "load_h0",
        bus="h0",
        carrier="hydrogen demand",
        p_set=pd.Series([0.5, 1.0, 1.5, 1.0, 0.5, 1.0], index=n.snapshots),
    )
    return n


def with_weightings(network: pypsa.Network) -> pypsa.Network:
    """Give ``network`` three snapshot weightings that all differ and are not 1.

    Per snapshot ``i`` the columns are ``objective = 2 + i``, ``generators =
    1.5 + 0.25 i`` and ``stores = 0.3 + 0.1 i``, so no two columns agree on any
    snapshot and a statistic reading the wrong column cannot match. Returns
    ``network`` for chaining.
    """
    ranks = range(len(network.snapshots))
    network.snapshot_weightings["objective"] = [2.0 + i for i in ranks]
    network.snapshot_weightings["generators"] = [1.5 + 0.25 * i for i in ranks]
    network.snapshot_weightings["stores"] = [0.3 + 0.1 * i for i in ranks]
    return network


def solved(network: pypsa.Network) -> pypsa.Network:
    """Optimize ``network`` with HiGHS in place and return it.

    Drops the ``obj`` column pypsa adds to ``sub_networks``, since a record cannot
    represent it.
    """
    _status, condition = network.optimize(solver_name="highs")
    assert condition == "optimal", condition
    if "obj" in network.sub_networks.columns:
        network.sub_networks = network.sub_networks.drop(columns=["obj"])
    return network
