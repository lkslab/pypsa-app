"""The networks the statistics parity suite runs on.

Each fixture is built and solved once per session with HiGHS, then written
through `write_record_dir`. A `Fixture` holds one or more members, the
pypsa network (the oracle's input) and the record the engine reads, each under
a fresh id.
"""

from __future__ import annotations

import logging
import uuid
import warnings
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pypsa
import pytest

from recordstats.cache import open_record
from recordstats.engine import compute_statistics
from tests.recordstats.networks import (
    example_network,
    exportable,
    solved,
    write_record_dir,
)
from tests.recordstats.oracle import pypsa_statistics
from tests.recordstats.sector_networks import (
    CO2_PRICES,
    HORIZONS,
    PATHWAY_PRICES,
    sector_network,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from recordstats.query import StatisticsFrame, StatisticsQuery
    from recordstats.reader import RecordReader

REPO_ROOT = Path(__file__).resolve().parents[2]
EUR_VALIDATOR = REPO_ROOT / "scripts" / "seed-networks" / "eur-validation-run.nc"

# Fixtures the full case set runs on, and the two that run the defaults only.
SMALL_FIXTURES = (
    "ac_dc_meshed",
    "storage_hvdc",
    "model_energy",
    "stochastic_network",
    "scigrid_de",
    "multi_period",
    "comparison",
)
LARGE_FIXTURES = ("carbon_management", "eur_validator")
# Hand-built networks that pin one edge of the record each. They run the
# `FOCUSED_CASES` of `cases.py` instead of the full grid.
FOCUSED_FIXTURES = (
    "empty_ports",
    "stochastic_nominal",
    "dynamic_efficiency",
    "stochastic_costs",
    "price_buses",
)
# Groups of solved members for the compare chart source; outside the parity grid.
COMPARE_FIXTURES = ("scenarios", "pathway")
ALL_FIXTURES = SMALL_FIXTURES + LARGE_FIXTURES + FOCUSED_FIXTURES


def group_of(fixture: str) -> pytest.MarkDecorator:
    """The xdist group that keeps `fixture` to one worker, so it is built once."""
    return pytest.mark.xdist_group(f"stats-{fixture}")


@dataclass(frozen=True)
class Member:
    """One network of a fixture: its id, the pypsa network and its record."""

    id: str
    network: pypsa.Network
    record: Path


@dataclass(frozen=True)
class Fixture:
    """A named set of networks (one, or two for the comparison)."""

    name: str
    members: tuple[Member, ...]

    @property
    def networks(self) -> list[str]:
        """The members' ids, in order."""
        return [m.id for m in self.members]

    @property
    def records(self) -> list[Path]:
        """The members' records, aligned with `networks`."""
        return [m.record for m in self.members]


def _quiet() -> None:
    logging.getLogger("pypsa").setLevel(logging.ERROR)
    logging.getLogger("linopy").setLevel(logging.ERROR)
    warnings.filterwarnings("ignore", category=FutureWarning)


def multi_period_cost_network() -> pypsa.Network:
    """An unsolved three-period network exercising every cost and weighting path.

    Three equal-length investment periods whose objective weightings differ
    from their years, snapshot weightings that all differ and are none of
    them 1, assets retiring mid-horizon, overnight and plain capital costs,
    fom costs, storage marginal costs, a committable generator with start-up,
    shut-down and stand-by costs, a three-port link, a Store and a StorageUnit.
    The quadratic marginal cost is set by `solve_multi_period`, since HiGHS
    solves no quadratic mixed-integer problem.
    """
    periods = [2030, 2035, 2040]
    n = pypsa.Network()
    stamps = [
        (period, ts)
        for period in periods
        for ts in pd.date_range(f"{period}-01-01", periods=3, freq="h")
    ]
    n.set_snapshots(pd.MultiIndex.from_tuples(stamps, names=["period", "timestep"]))
    n.investment_periods = periods
    n.investment_period_weightings["years"] = [5.0, 5.0, 5.0]
    n.investment_period_weightings["objective"] = [1.0, 0.8, 0.6]
    # The same three weights in every period: overnight_cost needs equal periods.
    for column, (base, step) in {
        "objective": (2.0, 1.0),
        "generators": (1.5, 0.25),
        "stores": (0.3, 0.1),
    }.items():
        n.snapshot_weightings[column] = [base + step * (i % 3) for i in range(9)]

    n.add(
        "Carrier",
        ["AC", "gas", "H2", "wind", "solar", "ccgt", "battery", "DC", "h2 store"],
    )
    n.add("Carrier", ["gas supply", "load shedding", "electrolysis", "gas to power"])
    n.add("Carrier", ["AC line", "demand"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Bus", "gas_bus", carrier="gas")
    n.add("Bus", "h2_bus", carrier="H2")

    n.add("Line", "ac01", bus0="b0", bus1="b1", carrier="AC line", x=0.1, r=0.01)
    n.c.lines.static.loc[
        "ac01", ["s_nom_extendable", "capital_cost", "build_year", "discount_rate"]
    ] = [True, 100.0, 2030, 0.05]
    n.add(
        "Link",
        "dc01",
        bus0="b0",
        bus1="b1",
        carrier="DC",
        p_nom_extendable=True,
        capital_cost=80.0,
        discount_rate=0.05,
        efficiency=0.97,
        build_year=2030,
        lifetime=30,
    )
    n.add(
        "Link",
        "electrolyser",
        bus0="b1",
        bus1="h2_bus",
        carrier="electrolysis",
        p_nom_extendable=True,
        overnight_cost=600.0,
        discount_rate=0.06,
        build_year=2030,
        lifetime=8,
        fom_cost=12.0,
        efficiency=0.7,
    )
    n.add(
        "Link",
        "chp",
        bus0="gas_bus",
        bus1="b0",
        bus2="h2_bus",
        carrier="gas to power",
        p_nom=30.0,
        efficiency=0.5,
        efficiency2=0.2,
        build_year=2030,
        lifetime=20,
        marginal_cost=2.0,
    )

    n.add(
        "Generator",
        "wind_1",
        bus="b0",
        carrier="wind",
        p_nom_extendable=True,
        p_nom_max=200.0,
        overnight_cost=1200.0,
        discount_rate=0.07,
        build_year=2030,
        lifetime=25,
        fom_cost=25.0,
        p_max_pu=[0.2, 0.7, 0.4] * 3,
    )
    n.add(
        "Generator",
        "solar_1",
        bus="b1",
        carrier="solar",
        p_nom_extendable=True,
        p_nom_max=150.0,
        capital_cost=70.0,
        discount_rate=0.05,
        fom_cost=8.0,
        build_year=2030,
        lifetime=25,
        p_max_pu=[0.0, 0.9, 0.3] * 3,
    )
    n.add(
        "Generator",
        "ccgt_old",
        bus="b0",
        carrier="ccgt",
        p_nom=50.0,
        build_year=2020,
        lifetime=12,
        marginal_cost=60.0,
    )
    n.add(
        "Generator",
        "peaker",
        bus="b1",
        carrier="ccgt",
        p_nom=40.0,
        committable=True,
        p_min_pu=0.3,
        start_up_cost=500.0,
        shut_down_cost=200.0,
        stand_by_cost=5.0,
        marginal_cost=45.0,
        build_year=2030,
        lifetime=10,
    )
    n.add(
        "Generator",
        "gas_source",
        bus="gas_bus",
        carrier="gas supply",
        p_nom=1000.0,
        marginal_cost=25.0,
    )
    n.add(
        "Generator",
        "shedding",
        bus="b0",
        carrier="load shedding",
        p_nom=500.0,
        marginal_cost=900.0,
    )

    n.add(
        "StorageUnit",
        "batt_1",
        bus="b1",
        carrier="battery",
        p_nom_extendable=True,
        max_hours=4.0,
        capital_cost=90.0,
        discount_rate=0.05,
        marginal_cost_storage=0.5,
        build_year=2030,
        lifetime=15,
    )
    n.add(
        "Store",
        "h2_tank",
        bus="h2_bus",
        carrier="h2 store",
        e_nom_extendable=True,
        capital_cost=5.0,
        discount_rate=0.05,
        marginal_cost_storage=0.2,
        build_year=2030,
        e_cyclic=True,
    )

    demand = pd.Series([40.0, 55.0, 45.0] * 3, index=n.snapshots)
    n.add("Load", "load_b0", bus="b0", carrier="demand", p_set=demand)
    n.add("Load", "load_b1", bus="b1", carrier="demand", p_set=demand * 0.6)
    n.add("Load", "load_h2", bus="h2_bus", carrier="demand", p_set=demand * 0.1)
    return n


def solve_multi_period(n: pypsa.Network) -> pypsa.Network:
    """Solve `n` over its investment periods, then add the quadratic cost."""
    _status, condition = n.optimize(multi_investment_periods=True, solver_name="highs")
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    n.c.generators.static.loc["ccgt_old", "marginal_cost_quadratic"] = 0.01
    n.c.generators.static.loc["peaker", "marginal_cost_quadratic"] = 0.02
    _set_prices(n)
    return n


def _set_prices(n: pypsa.Network) -> None:
    """Give every bus a price series that differs by period, snapshot and bus.

    The MIP the fixture solves has no duals, so its prices are all zero, which
    would make every market metric trivially agree. Like the quadratic cost,
    the statistics read this as an output, not as part of the objective.
    """
    position = np.arange(len(n.snapshots))[:, None]
    bus = np.arange(len(n.c.buses.static))[None, :]
    period = np.asarray(n.snapshots.get_level_values("period"))[:, None]
    values = 10.0 + 0.01 * (period - 2000) + 2.5 * position + 7.0 * bus
    n.c.buses.dynamic.marginal_price = pd.DataFrame(
        values, index=n.snapshots, columns=n.c.buses.static.index
    ).astype(float)


def _declared(n: pypsa.Network) -> pypsa.Network:
    """`n` with every carrier its components name declared, which a record needs."""
    named: set[str] = set()
    for c in n.components:
        if "carrier" in c.static:
            named |= set(c.static["carrier"].dropna()) - {""}
    declared = set(n.c.carriers.static.index.get_level_values("name"))
    missing = sorted(named - declared)
    if missing:
        n.add("Carrier", missing)
    return n


def _scigrid() -> pypsa.Network:
    n = example_network("scigrid_de")
    for column in ("voltage", "frequency"):
        first = n.c.buses.static[column].astype(str).str.split(";").str[0]
        n.c.buses.static[column] = pd.to_numeric(first, errors="coerce")
    return solved(_declared(n))


def _loaded(example: str) -> Callable[[], pypsa.Network]:
    def load() -> pypsa.Network:
        n = _declared(example_network(example))
        if example == "carbon_management":
            return n
        return solved(n)

    return load


def _stochastic() -> pypsa.Network:
    return solved(_declared(example_network("stochastic_network")))


def _multi_period() -> pypsa.Network:
    return solve_multi_period(multi_period_cost_network())


def _edge_network() -> pypsa.Network:
    """Three buses and a generator, the base of the hand-built focused networks."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "heat", "H2", "gas", "conv", "store"])
    n.add("Bus", "b0", carrier="AC")
    n.add("Bus", "b1", carrier="heat")
    n.add("Bus", "b2", carrier="H2")
    n.add("Generator", "gen", bus="b0", carrier="gas", p_nom=100.0, marginal_cost=10.0)
    n.add("Load", "load", bus="b0", p_set=[1.0, 2.0])
    return n


def _empty_ports() -> pypsa.Network:
    """Three links: `x` and `z` have two ports and an empty `bus2`, `y` has three.

    pypsa leaves NaN in `efficiency2` for a link added before the column
    exists (`x`), while `z`, added after it, holds the default 1. The record
    cannot carry the NaN, so it is set to the default here.
    """
    n = _edge_network()
    n.add("Link", "x", bus0="b0", bus1="b1", p_nom=10.0, efficiency=0.5, carrier="conv")
    n.add(
        "Link",
        "y",
        bus0="b0",
        bus1="b1",
        bus2="b2",
        p_nom=10.0,
        efficiency=0.9,
        efficiency2=0.2,
        carrier="conv",
    )
    n.add("Link", "z", bus0="b0", bus1="b1", p_nom=4.0, efficiency=0.8, carrier="conv")
    n.c.links.static["efficiency2"] = n.c.links.static["efficiency2"].fillna(1.0)
    return solved(_declared(n))


def _shared_nominal_results(n: pypsa.Network) -> pypsa.Network:
    """`n` with each `*_nom_opt` the same in every scenario, like the record."""
    for c in n.components:
        for column in ("p_nom_opt", "s_nom_opt", "e_nom_opt"):
            if column in c.static:
                by_name = c.static[column].groupby(level="name", sort=False)
                c.static[column] = by_name.transform("first")
    return n


def _stochastic_nominal() -> pypsa.Network:
    """Two scenarios in which `p_nom`, `s_nom`, `e_nom` and `max_hours` differ."""
    n = _edge_network()
    n.add("Bus", "b3", carrier="AC")
    n.add("Generator", "wind", bus="b0", carrier="gas", p_nom=5.0)
    n.add("StorageUnit", "su", bus="b0", carrier="store", p_nom=1.0, max_hours=6.0)
    n.add("Link", "x", bus0="b0", bus1="b1", p_nom=10.0, efficiency=0.5, carrier="conv")
    n.add("Line", "ln", bus0="b0", bus1="b3", s_nom=20.0, x=0.1, carrier="AC")
    n.add("Store", "st", bus="b0", carrier="store", e_nom=4.0)
    n.set_scenarios({"s1": 0.5, "s2": 0.5})
    n.c.lines.static.loc[("s2", "ln"), "s_nom"] = 30.0
    n.c.stores.static.loc[("s2", "st"), "e_nom"] = 9.0
    static = n.c.generators.static
    static.loc[("s2", "wind"), "p_nom"] = 8.0
    n.c.storage_units.static.loc[("s2", "su"), "max_hours"] = 2.0
    n.c.storage_units.static.loc[("s2", "su"), "p_nom"] = 3.0
    n.c.links.static.loc[("s2", "x"), "p_nom"] = 7.0
    return _shared_nominal_results(solved(_declared(n)))


def _dynamic_efficiency() -> pypsa.Network:
    """A link with a static `efficiency` of 0.5 and a series that overrides it."""
    n = _edge_network()
    n.add("Link", "x", bus0="b0", bus1="b1", p_nom=10.0, efficiency=0.5, carrier="conv")
    n.add("Link", "y", bus0="b0", bus1="b2", p_nom=10.0, efficiency=0.9, carrier="conv")
    n.c.links.dynamic.efficiency = pd.DataFrame({"x": [0.3, 0.4]}, index=n.snapshots)
    return solved(_declared(n))


def _dynamic_generator_efficiency() -> pypsa.Network:
    """A gas generator whose `efficiency` series overrides its static 0.5."""
    n = _edge_network()
    n.c.carriers.static.loc["gas", "co2_emissions"] = 0.2
    n.c.generators.static.loc["gen", "efficiency"] = 0.5
    n.c.generators.dynamic.efficiency = pd.DataFrame(
        {"gen": [0.4, 0.25]}, index=n.snapshots
    )
    return solved(_declared(n))


def _stochastic_costs() -> pypsa.Network:
    """Two scenarios in which the capital, overnight, fom and marginal costs differ.

    `wind` and `x` are extendable. `gas` has a marginal cost series, `wind` and
    `x` a static one per scenario.
    """
    n = _edge_network()
    n.add("Bus", "b3", carrier="AC")
    n.add("Load", "load3", bus="b3", p_set=[1.0, 2.0])
    n.add(
        "Generator",
        "wind",
        bus="b0",
        carrier="gas",
        p_nom_extendable=True,
        p_nom_max=1.0,
        capital_cost=1.0,
        discount_rate=0.05,
        fom_cost=3.0,
        marginal_cost=1.0,
        p_max_pu=[0.5, 0.8],
    )
    n.add(
        "Link",
        "x",
        bus0="b0",
        bus1="b3",
        carrier="conv",
        p_nom_extendable=True,
        overnight_cost=500.0,
        discount_rate=0.05,
        lifetime=20,
        fom_cost=2.0,
        marginal_cost=0.1,
    )
    n.set_scenarios({"s1": 0.5, "s2": 0.5})
    generators = n.c.generators.static
    generators.loc[("s2", "wind"), ["capital_cost", "fom_cost", "marginal_cost"]] = [
        1.5,
        5.0,
        2.0,
    ]
    links = n.c.links.static
    links.loc[("s2", "x"), ["overnight_cost", "fom_cost", "marginal_cost"]] = [
        700.0,
        4.0,
        0.3,
    ]
    series = pd.DataFrame(
        {("s1", "gen"): [10.0, 20.0], ("s2", "gen"): [30.0, 5.0]},
        index=n.snapshots,
    )
    series.columns = series.columns.set_names(["scenario", "name"])
    n.c.generators.dynamic.marginal_cost = series
    return solved(_declared(n))


def _price_buses() -> pypsa.Network:
    """One bus with load, one hosting only an idle generator, one with no asset,
    one hosting only an inactive generator.

    Under load weighting the first has a price, the second and fourth withdraw
    nothing (no price: pypsa lists a bus its inactive assets sit on) and the
    third counts weight 1. The prices are set after the solve, where the duals
    of the idle bus are degenerate.
    """
    n = _edge_network()
    n.add("Bus", "b3", carrier="AC")
    n.add("Generator", "idle", bus="b1", carrier="gas", p_nom=10.0, marginal_cost=4.0)
    n.add(
        "Generator",
        "off",
        bus="b3",
        carrier="gas",
        p_nom=10.0,
        marginal_cost=4.0,
        active=False,
    )
    solved(_declared(n))
    n.c.buses.dynamic.marginal_price = pd.DataFrame(
        {"b0": [10.0, 12.0], "b1": [7.0, 8.0], "b2": [3.0, 5.0], "b3": [2.0, 6.0]},
        index=n.snapshots,
    )
    return n


def _eur() -> pypsa.Network:
    return pypsa.Network(str(EUR_VALIDATOR))


def _scaled_ac_dc_meshed(factor: float) -> pypsa.Network:
    """A freshly solved `ac_dc_meshed` with every load scaled by `factor`."""
    n = _declared(example_network("ac_dc_meshed"))
    n.c.loads.static["p_set"] = n.c.loads.static["p_set"] * factor
    if not n.c.loads.dynamic.p_set.empty:
        n.c.loads.dynamic.p_set = n.c.loads.dynamic.p_set * factor
    return solved(n)


def _ac_dc_meshed_americas() -> pypsa.Network:
    """`ac_dc_meshed` with every bus moved 80 degrees west, to about -81..-70 lon."""
    n = _loaded("ac_dc_meshed")()
    n.c.buses.static["x"] = n.c.buses.static["x"] - 80.0
    return n


BUILDERS: dict[str, Callable[[], pypsa.Network]] = {
    "ac_dc_meshed": _loaded("ac_dc_meshed"),
    "ac_dc_meshed_americas": _ac_dc_meshed_americas,
    "storage_hvdc": _loaded("storage_hvdc"),
    "model_energy": _loaded("model_energy"),
    "sector_coupled": lambda: solved(sector_network(CO2_PRICES[0])),
    "stochastic_network": _stochastic,
    "scigrid_de": _scigrid,
    "multi_period": _multi_period,
    "carbon_management": _loaded("carbon_management"),
    "eur_validator": _eur,
    "empty_ports": _empty_ports,
    "stochastic_nominal": _stochastic_nominal,
    "dynamic_efficiency": _dynamic_efficiency,
    "dynamic_generator_efficiency": _dynamic_generator_efficiency,
    "stochastic_costs": _stochastic_costs,
    "price_buses": _price_buses,
}


class FixtureStore:
    """Builds fixtures on demand into `root`, each once, and memoizes their answers."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._built: dict[str, Fixture] = {}
        self._open = ExitStack()
        self._readers: dict[Path, RecordReader] = {}
        self._computed: dict[tuple[str, str], StatisticsFrame] = {}
        self._oracled: dict[tuple[str, str], pd.DataFrame] = {}

    def get(self, name: str) -> Fixture:
        """The fixture `name`, solved and written on first use."""
        if name not in self._built:
            self._built[name] = self._build(name)
        return self._built[name]

    def reader(self, member: Member) -> RecordReader:
        """`member`'s record, opened once, so its static frames are read once."""
        if member.record not in self._readers:
            self._readers[member.record] = self._open.enter_context(
                open_record(member.record)
            )
        return self._readers[member.record]

    def compute(self, query: StatisticsQuery, fixture: Fixture) -> StatisticsFrame:
        """The engine's answer to `query`, a one-member fixture on its shared open."""
        # The whole query, since a filter or a time mode changes the answer too.
        key = (fixture.name, query.model_dump_json())
        if key not in self._computed:
            if len(fixture.members) == 1:
                frame = self.reader(fixture.members[0]).statistics(query)
            else:
                frame = compute_statistics(query, fixture.records)
            self._computed[key] = frame
        return self._computed[key]

    def oracle(self, query: StatisticsQuery, fixture: Fixture) -> pd.DataFrame:
        """pypsa's answer to `query`. A refusal is raised again on every call."""
        key = (fixture.name, query.model_dump_json())
        if key not in self._oracled:
            self._oracled[key] = pypsa_statistics(query, fixture)
        return self._oracled[key]

    def close(self) -> None:
        """Close every record `reader` opened."""
        self._open.close()
        self._readers.clear()

    def _build(self, name: str) -> Fixture:
        _quiet()
        members: tuple[Member, ...]
        if name == "comparison":
            members = (
                self._member(_scaled_ac_dc_meshed(1.0)),
                self._member(_scaled_ac_dc_meshed(1.25)),
            )
        elif name == "scenarios":
            members = tuple(
                self._member(solved(sector_network(price))) for price in CO2_PRICES
            )
        elif name == "pathway":
            members = tuple(
                self._member(solved(sector_network(price, horizon)))
                for horizon, price in zip(HORIZONS, PATHWAY_PRICES, strict=True)
            )
        else:
            members = (self._member(BUILDERS[name]()),)
        return Fixture(name, members)

    def _member(self, network: pypsa.Network) -> Member:
        # Record and oracle must see the same, exportable network.
        network = exportable(network)
        member_id = str(uuid.uuid4())
        record = self.root / member_id
        write_record_dir(network, record)
        return Member(member_id, network, record)


@pytest.fixture(scope="session")
def stats_fixtures(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FixtureStore]:
    """Builds the parity fixtures on first use and keeps them for the session."""
    root: Path = tmp_path_factory.mktemp("statistics-records")
    store = FixtureStore(root)
    yield store
    store.close()


def require_stats_group(items: Sequence[pytest.Item]) -> None:
    """Refuse a `stats_fixtures` test outside exactly one xdist group.

    xdist joins the names of every group mark on an item into a new group.
    """
    offenders = []
    for item in items:
        if "stats_fixtures" not in getattr(item, "fixturenames", ()):
            continue
        groups = {
            str(mark.args[0]) if mark.args else str(mark.kwargs.get("name"))
            for mark in item.iter_markers("xdist_group")
        }
        if len(groups) != 1:
            offenders.append(f"{item.nodeid} ({', '.join(sorted(groups)) or 'none'})")
    if offenders:
        msg = "stats_fixtures tests need exactly one xdist_group, as group_of(...):\n"
        raise pytest.UsageError(msg + "\n".join(offenders))


def items_under(directory: Path, items: Sequence[pytest.Item]) -> list[pytest.Item]:
    """The items under `directory`, since a conftest hook sees the whole session."""
    return [item for item in items if item.path.is_relative_to(directory)]
