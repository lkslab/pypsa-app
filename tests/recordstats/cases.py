"""The parity case table: one-factor-at-a-time from each metric's defaults.

`PROFILES` registers a metric with a `Profile` (does it have a time axis, and
which metric-specific cases does it add), and the case set is generated from it.

A case's query is built from the fixture it runs on, since the carriers to
filter by differ per network. The small fixtures run every case, the large
ones (`carbon_management`, the eur validator) only the defaults,
`bus_carrier="AC"` and `groupby=False`.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from recordstats.groupers import known_groupers
from tests.recordstats.fixtures import (
    FOCUSED_FIXTURES,
    LARGE_FIXTURES,
    SMALL_FIXTURES,
    group_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from _pytest.mark import ParameterSet

    from tests.recordstats.fixtures import Fixture

GROUPER_NAMES = tuple(known_groupers())

# The fixtures that also run every `[grouper, "carrier"]` pair.
PAIR_FIXTURES = ("ac_dc_meshed", "model_energy")


@dataclass(frozen=True)
class Case:
    """One parity case: a metric on a fixture with one option varied."""

    metric: str
    fixture: str
    slug: str
    build: Callable[[Fixture], dict[str, Any]]

    @property
    def id(self) -> str:
        """The pytest id."""
        return f"{self.metric}-{self.fixture}-{self.slug}"

    def query(self, fixture: Fixture) -> dict[str, Any]:
        """The `StatisticsQuery` options, bar `metric` and `networks`."""
        return self.build(fixture)


@dataclass(frozen=True)
class Profile:
    """What the case generator needs to know about a metric.

    `extras` are metric-specific one-factor cases, slug to the options.
    `grid` replaces the generic one-factor grid for a metric whose options are
    not the asset metrics' (`prices` is per bus), and `focused` then names, per
    hand-built fixture, the cases that still make sense for it.
    """

    time: bool = False
    # An app extension has no pypsa statistic: its cases only have to run.
    extension: bool = False
    extras: dict[str, dict[str, Any]] = field(default_factory=dict)
    grid: dict[str, Callable[[Fixture], dict[str, Any]]] | None = None
    focused: dict[str, frozenset[str]] | None = None


PROFILES: dict[str, Profile] = {
    "installed_capacity": Profile(extras={"storage": {"storage": True}}),
    "optimal_capacity": Profile(extras={"storage": {"storage": True}}),
    "expanded_capacity": Profile(extras={"storage": {"storage": True}}),
    "capex": Profile(),
    "installed_capex": Profile(),
    "expanded_capex": Profile(),
    "overnight_cost": Profile(),
    "fom": Profile(),
    "opex": Profile(
        time=True,
        extras={
            f"cost_types-{cost}": {"cost_types": [cost]}
            for cost in (
                "marginal_cost",
                "marginal_cost_quadratic",
                "marginal_cost_storage",
                "spill_cost",
                "start_up_cost",
                "shut_down_cost",
                "stand_by_cost",
            )
        }
        | {"cost_types-pair": {"cost_types": ["marginal_cost", "stand_by_cost"]}},
    ),
    "system_cost": Profile(time=True),
    "energy_balance": Profile(
        time=True,
        extras={f"direction-{d}": {"direction": d} for d in ("supply", "withdrawal")},
    ),
    "emissions": Profile(time=True, extension=True),
    "supply": Profile(time=True),
    "withdrawal": Profile(time=True),
    "transmission": Profile(time=True),
    "curtailment": Profile(time=True),
    "capacity_factor": Profile(time=True),
    "revenue": Profile(
        time=True,
        extras={f"direction-{d}": {"direction": d} for d in ("input", "output")},
    ),
    "market_value": Profile(time=True),
}


def _most_common(values: list[str]) -> list[str]:
    return [v for v, _ in Counter(v for v in values if v).most_common()]


def _carrier(fixture: Fixture) -> str:
    network = fixture.members[0].network
    for component in ("generators", "links", "stores", "storage_units"):
        carriers = _most_common(
            network.components[component].static.get("carrier", []).tolist()
        )
        if carriers:
            return carriers[0]
    return "AC"


def _bus_carriers(fixture: Fixture) -> list[str]:
    carriers = _most_common(fixture.members[0].network.c.buses.static.carrier.tolist())
    if "AC" in carriers:
        carriers.remove("AC")
        carriers.insert(0, "AC")
    return carriers


def _regex_of(name: str) -> str:
    """A regex matching `name` that is not itself a carrier name."""
    return f"{name[1:]}$" if len(name) > 1 else f"{name}.*"


def _fixed(**options: Any) -> Callable[[Fixture], dict[str, Any]]:
    return lambda _fixture: dict(options)


def _filters(**make: Callable[[Fixture], Any]) -> Callable[[Fixture], dict[str, Any]]:
    def build(fixture: Fixture) -> dict[str, Any]:
        return {"filters": {k: f(fixture) for k, f in make.items()}}

    return build


def _option_cases() -> dict[str, Callable[[Fixture], dict[str, Any]]]:
    cases: dict[str, Callable[[Fixture], dict[str, Any]]] = {"default": _fixed()}
    for grouper in GROUPER_NAMES:
        cases[f"groupby-{grouper}"] = _fixed(groupby=[grouper])
    cases["groupby-bus-carrier"] = _fixed(groupby=["bus", "carrier"])
    cases["groupby-false"] = _fixed(groupby=False)
    cases["carrier-exact"] = _filters(carrier=_carrier)
    cases["carrier-regex"] = _filters(carrier=lambda f: _regex_of(_carrier(f)))
    cases["bus_carrier-exact"] = _filters(bus_carrier=lambda f: _bus_carriers(f)[0])
    cases["bus_carrier-regex"] = _filters(
        bus_carrier=lambda f: _regex_of(_bus_carriers(f)[0])
    )
    cases["bus_carrier-list"] = _filters(bus_carrier=lambda f: _bus_carriers(f)[:2])
    cases["at_port-0"] = _filters(at_port=lambda _f: 0)
    cases["at_port-all"] = _filters(at_port=lambda _f: "all")
    cases["at_port-0-1"] = _filters(at_port=lambda _f: [0, 1])
    cases["components-subset"] = _filters(
        components=lambda _f: ["Generator", "Link", "StorageUnit"]
    )
    return cases


def _price_cases() -> dict[str, Callable[[Fixture], dict[str, Any]]]:
    """`prices` takes a bus grouper, a weighting, a time mode and a bus carrier."""
    cases: dict[str, Callable[[Fixture], dict[str, Any]]] = {"default": _fixed()}
    for grouper in GROUPER_NAMES:
        cases[f"groupby-{grouper}"] = _fixed(groupby=[grouper])
        cases[f"groupby-{grouper}-time"] = _fixed(groupby=[grouper], weighting="time")
    cases["groupby-false"] = _fixed(groupby=False)
    cases["groupby-pair"] = _fixed(groupby=["bus_carrier", "name"])
    cases["weighting-time"] = _fixed(weighting="time")
    cases["groupby_time-none"] = _fixed(groupby_time="none")
    cases["groupby_time-none-name"] = _fixed(groupby=["name"], groupby_time="none")
    cases["groupby_time-mean"] = _fixed(groupby_time="mean")
    cases["bus_carrier-exact"] = _filters(bus_carrier=lambda f: _bus_carriers(f)[0])
    cases["bus_carrier-list"] = _filters(bus_carrier=lambda f: _bus_carriers(f)[:2])
    cases["bus_carrier-groupby"] = lambda f: {
        "groupby": ["bus_carrier"],
        "filters": {"bus_carrier": _bus_carriers(f)[:2]},
    }
    cases["bus_carrier-time"] = lambda f: {
        "weighting": "time",
        "filters": {"bus_carrier": _bus_carriers(f)[0]},
    }
    return cases


# `prices` is per bus, so it runs its own grid instead of the asset metrics'.
PROFILES["prices"] = Profile(
    grid=_price_cases(),
    # The only hand-built fixture whose solve leaves prices to read.
    focused={
        "stochastic_costs": frozenset({"default", "groupby-name"}),
        "price_buses": frozenset({"default", "groupby-name"}),
    },
)


def _pair_cases() -> dict[str, Callable[[Fixture], dict[str, Any]]]:
    """`groupby=[g, "carrier"]` for every grouper but `carrier` itself."""
    return {
        f"groupby-{g}-carrier": _fixed(groupby=[g, "carrier"])
        for g in GROUPER_NAMES
        if g != "carrier"
    }


_LARGE_CASES = {
    "default": _fixed(),
    "bus_carrier-AC": _filters(bus_carrier=lambda _f: "AC"),
    "groupby-false": _fixed(groupby=False),
}


# The hand-built fixtures run these cases only, for every registered metric.
FOCUSED_CASES: dict[str, dict[str, dict[str, Any]]] = {
    "empty_ports": {
        "default": {},
        "at_port-all": {"filters": {"at_port": "all"}},
        "at_port-2": {"filters": {"at_port": [2]}},
        "at_port-all-groupby-bus": {
            "filters": {"at_port": "all"},
            "groupby": ["bus"],
        },
        "at_port-all-groupby-false": {
            "filters": {"at_port": "all"},
            "groupby": False,
        },
        "bus_carrier-H2": {"filters": {"bus_carrier": "H2"}},
        "bus_carrier-regex": {"filters": {"bus_carrier": "H.*"}},
    },
    "stochastic_nominal": {
        "default": {},
        "groupby-name": {"groupby": ["name"]},
        "storage": {"storage": True},
        "at_port-all": {"filters": {"at_port": "all"}},
    },
    "stochastic_costs": {
        "default": {},
        "groupby-name": {"groupby": ["name"]},
        "at_port-all": {"filters": {"at_port": "all"}},
    },
    "price_buses": {
        "default": {},
        "groupby-name": {"groupby": ["name"]},
    },
    "dynamic_efficiency": {
        "at_port-1": {"filters": {"at_port": [1]}},
        "at_port-all": {"filters": {"at_port": "all"}},
    },
}


def build_cases() -> list[Case]:
    """Every parity case of every registered metric."""
    cases: list[Case] = []
    options = _option_cases()
    for metric, profile in PROFILES.items():
        variants = dict(options) if profile.grid is None else dict(profile.grid)
        if profile.time:
            for mode in ("sum", "mean", "none"):
                variants[f"groupby_time-{mode}"] = _fixed(groupby_time=mode)
        for slug, extra in profile.extras.items():
            variants[slug] = _fixed(**extra)
        # prices x ["bus", "carrier"] is refused by the engine at construction
        # and by pypsa ("Grouping prices by 'bus' is not supported"): the
        # harness counts that as refusal parity.
        pairs = {s: b for s, b in _pair_cases().items() if s not in variants}
        for fixture in SMALL_FIXTURES:
            cases.extend(Case(metric, fixture, s, b) for s, b in variants.items())
            if fixture in PAIR_FIXTURES:
                cases.extend(Case(metric, fixture, s, b) for s, b in pairs.items())
        for fixture in LARGE_FIXTURES:
            cases.extend(Case(metric, fixture, s, b) for s, b in _LARGE_CASES.items())
        for fixture, focused in FOCUSED_CASES.items():
            cases.extend(
                Case(metric, fixture, slug, _fixed(**dict(options)))
                for slug, options in focused.items()
                # `storage` is an option of the capacity metrics only.
                if ("storage" not in options or "storage" in profile.extras)
                and (
                    profile.focused is None or slug in profile.focused.get(fixture, ())
                )
            )
    return cases


CASES = build_cases()


def in_gate(case: Case) -> bool:
    """Whether the PR gate runs `case`: every focused case, else the default."""
    return case.fixture in FOCUSED_FIXTURES or case.slug == "default"


def case_params() -> list[ParameterSet]:
    """`CASES` as pytest params in their fixture's xdist group, `slow` off the gate."""
    return [
        pytest.param(
            case,
            id=case.id,
            marks=[group_of(case.fixture)]
            + ([] if in_gate(case) else [pytest.mark.slow]),
        )
        for case in CASES
    ]
