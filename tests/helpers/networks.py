"""Shared network-record and upload/import helpers for network tests."""

from __future__ import annotations

import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.error import HTTPError
from urllib.request import urlretrieve

import duckdb
import pandas as pd
import pypsa
import pypsa.examples
from pypsa.network.names import unchecked_names
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import (
    RECORD_FORMAT,
    ConversionStamp,
    _stamp_manifest,
    write_network_record,
)
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import Project, User
from tests.helpers.jobs import drain_jobs
from tests.helpers.users import add_project
from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    import httpx
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session


def example_network(name: str) -> pypsa.Network:
    """`pypsa.examples.<name>()`, safe to call from concurrent xdist workers.

    pypsa downloads straight into its cache path and trusts any file there, so
    a second worker can open a half-written download. Fetch into a temp file
    and rename it into place first, so the cache only ever holds whole files.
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


def sited_network() -> pypsa.Network:
    """AC buses a0..a2, H2 buses h0/h1, one of each branch shape.

    `line1` and `tr1` are plain AC transmission. `dc1` is a transmission link
    with its own carrier. `electro1` is a conversion link (one AC port, one H2
    port). `conv3` is a three-port link transmitting AC (bus0/bus1) while also
    converting to H2 at bus2, so it counts `p_nom * efficiency2` there.
    `pipeline1` is H2-H2 transmission. Every carrier is registered and no
    member shares a name with one, which a record refuses.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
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
        ],
    )
    n.add("Bus", ["a0", "a1", "a2"], carrier="AC")
    n.add("Bus", ["h0", "h1"], carrier="H2")

    n.add("Line", "line1", bus0="a0", bus1="a1", s_nom=100.0, carrier="AC line")
    n.add("Transformer", "tr1", bus0="a1", bus1="a2", s_nom=50.0)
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
    n.add("Generator", "wind1", bus="a0", carrier="wind", p_nom=10.0)
    n.add("Generator", "solarX", bus="a1", carrier="solar", p_nom=5.0, active=False)
    n.add("StorageUnit", "batt1", bus="a2", carrier="battery", p_nom=15.0)
    n.add("Store", "store1", bus="h0", carrier="hydrogen storage", e_nom=8.0)
    n.add("Load", "load1", bus="a1")
    return n


def drop_record_rows(
    file: Path, where: str, params: list[object] | None = None
) -> None:
    """Delete the rows of one record parquet `file` matching the SQL `where`.

    A test-only surgical edit: a record's own writer always emits a row for
    every member, so a genuinely row-less one can only be made by editing the
    file. Rewritten through DuckDB itself so the column types survive, which a
    pandas round trip would not (an all-null column comes back as INTEGER).
    """
    scratch = file.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{file}') WHERE NOT ({where})) "
        f"TO '{scratch}' (FORMAT PARQUET)",
        params or [],
    )
    con.close()
    scratch.replace(file)


def dtype_clash_network() -> pypsa.Network:
    """A valid network the record format refuses: `voltage` is an integer on
    Bus and a float on Line, and one record attribute has one dtype."""
    n = pypsa.Network()
    n.add("Carrier", "AC")
    n.add("Bus", ["b0", "b1"], carrier="AC", voltage=380)
    n.add("Line", "l0", bus0="b0", bus1="b1", carrier="AC", voltage=380.5)
    return n


def clashing_network_file(
    path: Path, clashing: tuple[str, ...] = ("Load", "Store", "Link")
) -> Path:
    """A netCDF at ``path`` where a member of each ``clashing`` type reuses a bus name.

    netCDF export runs no clash check, so pypsa's loader suffixes those
    members on the way back in, one rename per type.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", ["b0", "b1"])
    with unchecked_names(n):
        for component in clashing:
            if component == "Link":
                n.add("Link", "b1", bus0="b0", bus1="b1", p_nom=1)
            else:
                n.add(component, "b0", bus="b0")
    path.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(path)
    return path


def dispatch_network(*, snapshots: pd.Index | None = None) -> pypsa.Network:
    """The phase-1 sited shape, extended with 6 hourly snapshots to dispatch.

    Same buses and branches as `test_map_metrics._sited_network`: AC buses
    a0..a2, H2 buses h0/h1, one of each branch shape (`line1`/`tr1` plain AC
    transmission, `dc1` a transmission link, `electro1` an AC->H2 conversion
    link, `conv3` a three-port AC/AC/H2 link, `pipeline1` H2-H2 transmission).
    `line1`/`tr1` carry `x`/`r` so `optimize` can post-process them. Loads at
    `a2` and `h0` vary over the snapshots. `wind1` prices through
    `marginal_cost` so the LP has a well-posed objective.

    `snapshots` defaults to 6 hourly snapshots from 2024-01-01. Pass a
    differently-timed index of the same length to shift the time series, or
    `pd.RangeIndex(6)` for an integer (positional) snapshot axis.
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


def two_period_network() -> pypsa.Network:
    """A two-investment-period network, two snapshots per period."""
    n = pypsa.Network()
    n.set_snapshots(pd.MultiIndex.from_product([[2020, 2030], [0, 1]]))
    n.investment_periods = [2020, 2030]
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b", carrier="AC")
    n.add(
        "Generator",
        "g",
        bus="b",
        carrier="wind",
        p_nom=1.0,
        build_year=2020,
        lifetime=20,
    )
    n.add("Load", "l", bus="b", p_set=0.5)
    return n


def solved(network: pypsa.Network) -> pypsa.Network:
    """Optimize ``network`` with HiGHS in place and return it.

    Asserts the optimize call reaches the optimal termination condition. Drops
    the ``obj`` column pypsa's optimize adds to ``sub_networks``, if present,
    since a record cannot represent it - `write_network_record` would
    otherwise refuse the solved network.
    """
    _status, condition = network.optimize(solver_name="highs")
    assert condition == "optimal", condition
    if "obj" in network.sub_networks.columns:
        network.sub_networks = network.sub_networks.drop(columns=["obj"])
    return network


def add_network(
    project: Project,
    *,
    name: str = "net",
    rel: str | None = None,
    source_run_id: uuid.UUID | None = None,
) -> str:
    """A ready, app-stamped network record in ``project``'s workdir; returns its path.

    The record is a one-bus network. ``source_run_id`` stamps it as a run's
    output, so `run_networks` lists it.
    """
    rel = rel or f"networks/{name}-{uuid.uuid4().hex[:8]}.record"
    n = pypsa.Network(name=name)
    n.add("Bus", "b")
    add_record_network(project, rel, n)
    stamp_record(project, rel, name=name, run_id=source_run_id)
    return rel


def stamp_record(
    project: Project, rel: str, *, name: str, run_id: uuid.UUID | None = None
) -> None:
    """Stamp the record at ``rel`` the way a conversion would."""
    _stamp_manifest(
        project_dir(project) / rel,
        ConversionStamp(
            format=RECORD_FORMAT,
            name=name,
            origin="converted",
            run_id=str(run_id) if run_id else None,
            named=run_id is not None,
        ),
    )


@dataclass(frozen=True)
class RecordedNetwork:
    """A record in a project's workdir, addressed the way the API does."""

    project_id: uuid.UUID
    path: str
    record_dir: Path
    project: Project | None = None

    @property
    def ref(self) -> dict[str, str]:
        """The `project_id` and `network` fields a plot or statistics body carries."""
        return {"project_id": str(self.project_id), "network": self.path}

    def url(self, route: str = "") -> str:
        """The path-keyed route `route` (``"map"``, ``"export"``, ...)."""
        suffix = f"/{route}" if route else ""
        return f"/projects/{self.project_id}/networks{suffix}"

    def query(self, **params: object) -> dict[str, object]:
        """`params` plus this record's `path`, as the routes expect."""
        return {"path": self.path, **params}

    def get(
        self, client: TestClient, route: str = "", **params: object
    ) -> httpx.Response:
        return client.get(self.url(route), params=self.query(**params))


def add_project_record(
    db: Session, owner: User, network: pypsa.Network, rel: str | None = None
) -> RecordedNetwork:
    """A fresh project owned by ``owner`` holding ``network`` as a record."""
    project = add_project(db, owner)
    rel = rel or f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_network(project, rel, network)
    return RecordedNetwork(project.id, rel, project_dir(project) / rel, project)


def write_record_network(network: pypsa.Network, tmp_path: Path) -> RecordedNetwork:
    """Write ``network`` as a record in a new project's workdir.

    ``tmp_path`` is unused, kept so call sites read the same as before the
    record moved into the project.
    """
    del tmp_path
    with new_session() as db:
        system = db.scalar(select(User).where(User.username == "system"))
        project = add_project(db, system)
    rel = f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_network(project, rel, network)
    return RecordedNetwork(project.id, rel, project_dir(project) / rel)


def upload(client: TestClient, path: Path, project_id: str) -> str:
    """Upload ``path`` into ``project_id`` and return the queued task id."""
    res = client.post(
        f"/projects/{project_id}/networks/upload",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
    )
    assert res.status_code == 202, res.text
    return res.json()["task_id"]


def await_task(client: TestClient, task_id: str) -> dict:
    """Run the queued tasks in-process, then return the task's result envelope."""
    drain_jobs()

    def _check() -> dict | None:
        res = client.get(f"/tasks/status/{task_id}")
        assert res.status_code == 200, res.text
        body = res.json()
        if body["state"] in {"SUCCESS", "FAILURE"}:
            return body["result"] or {"status": "error", "error": body["error"]}
        return None

    return wait_for(
        _check, timeout=60.0, interval=0.05, message=f"task {task_id} never finished"
    )


def cutout_stub_nc(path: Path) -> Path:
    """A netCDF at ``path`` shaped like an atlite cutout: gridded data, no
    ``network_`` global attribute, so it is not a PyPSA network."""
    import netCDF4

    path.parent.mkdir(parents=True, exist_ok=True)
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("x", 2)
        ds.createVariable("influx", "f8", ("x",))[:] = [1.0, 2.0]
        ds.module = "era5"
    return path


def add_record_network(project: Project, rel: str, network: pypsa.Network) -> str:
    """Write ``network`` as an unstamped record at ``rel`` in the project's
    workdir, the way a workflow would, and return ``rel``."""
    dest = project_dir(project) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(network, dest)
    return rel


def technology_network() -> pypsa.Network:
    """One solved snapshot of a sector-coupled toy, every unit fixed so its
    capital cost is capital_cost x p_nom: building heat 6150 (pump 5000,
    boiler 1000, heater 100, collector 50), wind and solar 300, hydrogen 150.
    Carriers named as pypsa-eur names them: the technology cost chart's
    building heat, hydrogen supply and wind and solar families."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2013-01-01", periods=1, freq="h"))
    n.add(
        "Carrier",
        [
            *("AC", "heat", "gas", "H2", "demand", "onwind", "solar", "SMR"),
            *("rural solar thermal", "rural gas boiler", "rural air heat pump"),
            *("rural resistive heater", "H2 Electrolysis"),
        ],
    )
    n.add("Bus", "elec bus", carrier="AC")
    n.add("Bus", "heat bus", carrier="heat")
    n.add("Bus", "gas bus", carrier="gas")
    n.add("Bus", "h2 bus", carrier="H2")
    n.add("Generator", "gas supply", bus="gas bus", carrier="gas", p_nom=1e3)
    n.add(
        "Generator", "wind", bus="elec bus", carrier="onwind", p_nom=10, capital_cost=20
    )
    n.add("Generator", "pv", bus="elec bus", carrier="solar", p_nom=10, capital_cost=10)
    n.add(
        "Generator",
        "collector",
        bus="heat bus",
        carrier="rural solar thermal",
        p_nom=1,
        p_max_pu=0.5,
        capital_cost=50,
    )
    n.add(
        "Generator",
        "backup",
        bus="elec bus",
        carrier="AC",
        p_nom=1e3,
        marginal_cost=1e3,
    )
    links = [
        ("boiler", "gas bus", "heat bus", "rural gas boiler", 0.98, 10, 100),
        ("pump", "elec bus", "heat bus", "rural air heat pump", 3.6, 50, 100),
        ("heater", "elec bus", "heat bus", "rural resistive heater", 0.9, 1, 100),
        ("electrolyser", "elec bus", "h2 bus", "H2 Electrolysis", 0.62, 10, 10),
        ("reformer", "gas bus", "h2 bus", "SMR", 0.76, 5, 10),
    ]
    for name, bus0, bus1, carrier, eff, cost, p_nom in links:
        n.add(
            "Link",
            name,
            bus0=bus0,
            bus1=bus1,
            carrier=carrier,
            efficiency=eff,
            capital_cost=cost,
            p_nom=p_nom,
        )
    n.add("Load", "homes", bus="heat bus", carrier="demand", p_set=20)
    n.add("Load", "industry", bus="h2 bus", carrier="demand", p_set=2)
    n.add("Load", "power", bus="elec bus", carrier="demand", p_set=5)
    return solved(n)


def geothermal_industry_network() -> pypsa.Network:
    """One region `N0` of the fork's enhanced geothermal systems with the
    `industry_heat` switch on, two hourly snapshots, solved with HiGHS so
    every flow and `p_nom_opt` is consistent.

    The model-wide `EU enhanced geothermal systems` bus holds the free
    geothermal supply; two well links (carrier `geothermal heat`, the bus
    carrier's own, so the sankey folds them into the bus) bring 10 + 5 MW_th
    of it up to `N0 geothermal heat surface`, where an organic Rankine cycle
    makes electricity and the new `N0 geothermal industry heat 100-200` link
    (carrier `geothermal industry heat`, efficiency 0.8) feeds the
    `N0 heat100-200 industry` band bus beside a gas boiler off the `EU gas`
    bus (emitting into `co2 atmosphere`) and a capped high-temperature heat
    pump off `N0`. Onshore wind (11.5 MW, 80 % available in the second hour)
    falls short of the 10 MW electricity load in that hour, so the ORC is
    built (6.67 MW_th in, 0.8 MW out) and runs both hours; the other 8.33
    MW_th of geothermal heat go to industry (6.67 MW of its 8 MW band
    demand), the heat pump takes the first hour's surplus wind (0.53 MW in,
    1.33 MW of heat) and gas gives the second hour's last 1.33 MW. Every
    link is built and flows. The `EU` buses carry no coordinates, so N0 is
    the one placed site. Carriers carry the nice name and colour the fork's
    `sanitize_carriers` gives them.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2013-01-01", periods=2, freq="h"))
    carriers = {
        "AC": ("AC", "#70af1d"),
        "onwind": ("Onshore Wind", "#235ebc"),
        "electricity": ("electricity", "#110d63"),
        "gas": ("gas", "#e05b09"),
        "co2": ("co2", "#f29dae"),
        "geothermal heat": ("geothermal heat", "#ba91b1"),
        "geothermal organic rankine cycle": (
            "geothermal organic rankine cycle",
            "#ffbf00",
        ),
        "geothermal industry heat": ("Geothermal industry heat", "#c46a8a"),
        "heat100-200 industry": ("heat100-200 industry", "#8f2828"),
        "heat100-200 industry gas": ("heat100-200 industry gas", "#853403"),
        "heat100-200 industry industrial heat pump high temperature": (
            "heat100-200 industry industrial heat pump high temperature",
            "#2fb537",
        ),
    }
    for name, (nice_name, color) in carriers.items():
        n.add("Carrier", name, nice_name=nice_name, color=color)
    n.carriers.loc["gas", "co2_emissions"] = 0.198

    n.add("Bus", "N0", carrier="AC", x=10.0, y=50.0, country="DE", location="N0")
    n.add(
        "Generator",
        "N0 onwind",
        bus="N0",
        carrier="onwind",
        p_nom=11.5,
        p_max_pu=pd.Series([1.0, 0.8], index=n.snapshots),
    )
    n.generators.loc["N0 onwind", ["capital_cost", "marginal_cost"]] = (100.0, 1.0)
    n.add("Load", "N0 electricity", bus="N0", carrier="electricity", p_set=10.0)

    n.add("Bus", "EU gas", carrier="gas", location="EU", unit="MWh_LHV")
    n.add(
        "Generator",
        "EU gas supply",
        bus="EU gas",
        carrier="gas",
        p_nom=1e3,
        marginal_cost=30.0,
    )
    n.add("Bus", "co2 atmosphere", carrier="co2", location="EU", unit="t_co2")
    n.add("Store", "co2 atmosphere store", bus="co2 atmosphere", carrier="co2")
    n.stores.loc["co2 atmosphere store", ["e_nom_extendable", "e_min_pu"]] = (
        True,
        -1.0,
    )

    egs = "EU enhanced geothermal systems"
    n.add("Bus", egs, carrier="geothermal heat", location="EU", unit="MWh_th")
    n.add(
        "Generator",
        f"{egs} Generator",
        bus=egs,
        carrier="geothermal heat",
        p_nom_extendable=True,
    )
    surface = "N0 geothermal heat surface"
    n.add(
        "Bus",
        surface,
        carrier="geothermal heat",
        location="N0",
        x=10.0,
        y=50.0,
        unit="MWh_th",
    )
    for i, (p_nom_max, capital_cost) in enumerate([(10.0, 20.0), (5.0, 40.0)]):
        n.add(
            "Link",
            f"N0 enhanced geothermal {i}",
            bus0=egs,
            bus1=surface,
            carrier="geothermal heat",
            p_nom_extendable=True,
            p_nom_max=p_nom_max,
            capital_cost=capital_cost,
            efficiency=1.0,
        )
    n.add(
        "Link",
        "N0 geothermal organic rankine cycle",
        bus0=surface,
        bus1="N0",
        carrier="geothermal organic rankine cycle",
        p_nom_extendable=True,
        capital_cost=100.0,
        efficiency=0.12,
    )

    band = "N0 heat100-200 industry"
    n.add(
        "Bus",
        band,
        carrier="heat100-200 industry",
        location="N0",
        x=10.0,
        y=50.0,
        unit="MWh_th",
    )
    n.add(
        "Load",
        f"{band} demand",
        bus=band,
        carrier="heat100-200 industry",
        p_set=8.0,
    )
    n.add(
        "Link",
        f"{band} gas",
        bus0="EU gas",
        bus1=band,
        bus2="co2 atmosphere",
        carrier="heat100-200 industry gas",
        p_nom_extendable=True,
        capital_cost=60.0,
        efficiency=0.9,
        efficiency2=0.198,
    )
    n.add(
        "Link",
        f"{band} industrial heat pump high temperature",
        bus0="N0",
        bus1=band,
        carrier="heat100-200 industry industrial heat pump high temperature",
        p_nom_extendable=True,
        p_nom_max=1.5,
        capital_cost=50.0,
        efficiency=2.5,
    )
    n.add(
        "Link",
        "N0 geothermal industry heat 100-200",
        bus0=surface,
        bus1=band,
        carrier="geothermal industry heat",
        p_nom_extendable=True,
        capital_cost=30.0,
        efficiency=0.8,
    )
    return solved(n)
