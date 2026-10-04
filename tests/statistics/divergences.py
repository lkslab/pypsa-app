"""The strict registry of where the engine deliberately differs from pypsa.

An entry names a (metric, fixture, query) triple the engine answers
differently from pypsa's `n.statistics`, and why. `test_parity` skips exactly
these triples. `test_divergences` holds each entry to the engine's documented
value and fails once pypsa agrees (or stops raising), so an entry never
outlives the pypsa behaviour it records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.statistics.query import StatisticsQuery
from tests.statistics.cases import CASES, FOCUSED_CASES
from tests.statistics.fixtures import SMALL_FIXTURES, multi_period_cost_network

if TYPE_CHECKING:
    from collections.abc import Callable

    import pandas as pd

    from pypsa_app.backend.services.statistics.query import StatisticsFrame
    from tests.statistics.fixtures import Fixture


@dataclass(frozen=True)
class Divergence:
    """One expected divergence from pypsa.

    `query` holds the `StatisticsQuery` options bar `metric` and `networks`,
    exactly as the parity case builds them. `reason` names the pypsa doc line or
    sibling metric that contradicts pypsa's behaviour, `issue` the
    `lkstrp/PyPSA` Forgejo number when one is filed. `documented` asserts the
    engine's own value.
    """

    slug: str
    metric: str
    fixture: str
    query: dict[str, Any]
    reason: str
    issue: int | None = None
    documented: Callable[[StatisticsFrame, Fixture], None] = field(
        default=lambda _frame, _fixture: None, compare=False
    )


def _stochastic_groupby_false(metric: str) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # The same rows as grouping by name, which pypsa does answer.
        import pandas as pd

        from pypsa_app.backend.services.statistics.engine import compute_statistics
        from pypsa_app.backend.services.statistics.query import StatisticsQuery

        by_name = compute_statistics(
            StatisticsQuery(metric=metric, networks=fixture.networks, groupby=["name"]),
            fixture.records,
        )
        assert frame.dimensions == ("component", "scenario", "name")
        # Sums of floats in a different order differ in the last bits.
        pd.testing.assert_frame_equal(frame.frame, by_name.frame, rtol=1e-9)

    return Divergence(
        slug=f"{metric}-stochastic-groupby-false",
        metric=metric,
        fixture="stochastic_network",
        query={"groupby": False},
        reason=(
            "pypsa's `_aggregate_components` calls `rename_axis('name', axis=0)` on "
            "the (scenario, name) index of a stochastic network and raises "
            "TypeError, while every grouped query on the same network keeps the "
            "scenario level. The engine answers per (scenario, name)."
        ),
        documented=documented,
    )


def _expanded_storage(fixture: str) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa's own optimal and installed capacity (both take `storage`), put
        # through expanded_capacity's formula.
        import pandas as pd

        from tests.statistics.oracle import parity_failure, tidy

        parts = []
        for member in fixture.members:
            stats = member.network.statistics
            kwargs = {"storage": True, "nice_names": False, "drop_zero": False}
            optimal = stats.optimal_capacity(round=0, **kwargs)
            installed = stats.installed_capacity(round=0, **kwargs)
            installed = installed.reindex(optimal.index, fill_value=0)
            expanded = optimal.sub(installed).where(optimal.abs() > installed.abs(), 0)
            parts.append(tidy(expanded).assign(network=member.id))
        expected = pd.concat(parts, ignore_index=True)
        if len(fixture.members) == 1:
            expected = expected.drop(columns="network")
        assert frame.unit == "MWh"
        assert parity_failure(frame, expected) is None

    return Divergence(
        slug=f"expanded_capacity-{fixture}-storage",
        metric="expanded_capacity",
        fixture=fixture,
        query={"storage": True},
        reason=(
            "`expanded_capacity` takes no `storage` argument (TypeError) although "
            "`optimal_capacity` and `installed_capacity`, the two it is computed "
            "from, document and accept it. The engine applies `storage` to both."
        ),
        documented=documented,
    )


def _dynamic_efficiency(metric: str, slug: str, query: dict[str, Any]) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa with the overridden static efficiency at the attribute default,
        # the only value the record can offer for it.
        from tests.statistics.oracle import parity_failure, pypsa_statistics

        # A solved network cannot be copied, so set the value and put it back.
        static = fixture.members[0].network.c.links.static
        stored = static.loc["x", "efficiency"]
        static.loc["x", "efficiency"] = 1.0
        try:
            options = StatisticsQuery(metric=metric, networks=fixture.networks, **query)
            expected = pypsa_statistics(options, fixture)
        finally:
            static.loc["x", "efficiency"] = stored
        assert parity_failure(frame, expected) is None

    return Divergence(
        slug=f"{metric}-dynamic_efficiency-{slug}",
        metric=metric,
        fixture="dynamic_efficiency",
        query=query,
        reason=(
            "pypsa's `port_efficiency(dynamic=False)` reads the static "
            "`efficiency` of a link even when a series exists for it, but the "
            "record keeps only the series (its static cell is dropped on "
            "write), so the static value is gone. The engine uses the "
            "attribute default for such a port."
        ),
        documented=documented,
    )


def _nan_empty_port_efficiency(metric: str) -> Divergence:
    query: dict[str, Any] = {"filters": {"at_port": "all"}}

    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa with the NaN of every empty port at the attribute default, the
        # value the record reads for a port it stores no efficiency for.
        from tests.statistics.oracle import parity_failure, pypsa_statistics

        static = fixture.members[0].network.c.links.static
        stored = static.copy()
        for column in [c for c in static.columns if c.startswith("efficiency")]:
            static[column] = static[column].fillna(1.0)
        try:
            options = StatisticsQuery(metric=metric, networks=fixture.networks, **query)
            expected = pypsa_statistics(options, fixture)
        finally:
            fixture.members[0].network.c.links.static = stored
        assert parity_failure(frame, expected) is None

    return Divergence(
        slug=f"{metric}-multi_period-nan-empty-port-efficiency",
        metric=metric,
        fixture="multi_period",
        query=query,
        reason=(
            "A link added before another link's `bus2` exists keeps NaN in "
            "`efficiency2` in pypsa, so its empty port adds nothing, while a "
            "link added after it holds the default 1. The record stores a cell "
            "for neither, so both read as the default and the engine counts "
            "`p_nom * 1` at such a port."
        ),
        documented=documented,
    )


def _bus_carrier_regex(metric: str, fixture: str, regex: str) -> Divergence:
    query: dict[str, Any] = {"filters": {"bus_carrier": regex}}

    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa with the bus carriers the regex matches, spelled out as a list
        # (a list passes `bus_carrier_unit`).
        import re

        from tests.statistics.oracle import parity_failure, pypsa_statistics

        buses = fixture.members[0].network.c.buses.static.carrier
        matched = sorted(c for c in buses.dropna().unique() if re.search(regex, c))
        assert matched
        options = StatisticsQuery(
            metric=metric,
            networks=fixture.networks,
            filters={"bus_carrier": matched},
        )
        assert parity_failure(frame, pypsa_statistics(options, fixture)) is None

    return Divergence(
        slug=f"{metric}-{fixture}-bus-carrier-regex",
        metric=metric,
        fixture=fixture,
        query=query,
        reason=(
            "The filter docs accept a regex for `bus_carrier`, but the energy "
            "balance labels its unit with `bus_carrier_unit`, which looks the "
            "string up among the network's bus carriers and raises ValueError "
            "on a regex. The engine matches the regex like every other metric."
        ),
        documented=documented,
    )


def _neutralised(fixture: Fixture) -> dict[int, dict[str, Any]]:
    """Make every asset without a `p_max_pu` series show zero curtailment in pypsa.

    pypsa's headroom of such an asset is its static `p_max_pu * p_nom_opt - p`.
    Setting its `p` to that product zeroes it. Returns what to put back.
    """
    saved: dict[int, dict[str, Any]] = {}
    for i, member in enumerate(fixture.members):
        n = member.network
        saved[i] = {}
        for c in n.components:
            dynamic = c.dynamic
            if "p_max_pu" not in dynamic or "p_nom_opt" not in c.static:
                continue
            if dynamic.p.empty:
                continue
            ceiling = n.get_switchable_as_dense(c.name, "p_max_pu") * c.static.p_nom_opt
            with_series = set(dynamic.p_max_pu.columns)
            columns = [x for x in dynamic.p.columns if x not in with_series]
            saved[i][c.name] = (columns, dynamic.p[columns].copy())
            dynamic.p[columns] = ceiling[columns]
    return saved


def _restored(fixture: Fixture, saved: dict[int, dict[str, Any]]) -> None:
    for i, member in enumerate(fixture.members):
        for name, (columns, values) in saved[i].items():
            member.network.c[name].dynamic.p[columns] = values


def _curtailment_series_only(
    fixture: str, slug: str, query: dict[str, Any]
) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa with the static-headroom assets' curtailment taken to zero.
        from tests.statistics.oracle import parity_failure, pypsa_statistics

        options = StatisticsQuery(
            metric="curtailment", networks=fixture.networks, **query
        )
        saved = _neutralised(fixture)
        try:
            expected = pypsa_statistics(options, fixture)
        finally:
            _restored(fixture, saved)
        assert parity_failure(frame, expected) is None

    return Divergence(
        slug=f"curtailment-p-max-pu-series-{fixture}-{slug}",
        metric="curtailment",
        fixture=fixture,
        query=query,
        reason=(
            'The docstring says curtailment "only considers assets with a '
            "p_max_pu time series\", but pypsa's code takes "
            "`get_switchable_as_dense`, which also fills a static `p_max_pu`, so "
            "an asset without a series (a dispatchable generator at 1 p.u.) "
            "counts its whole unused headroom. The engine follows the docstring."
        ),
        documented=documented,
    )


def _period_objective(fixture: Fixture) -> pd.Series:
    return fixture.members[0].network.investment_period_weightings["objective"]


def _weighted_by_period(frame: pd.DataFrame, fixture: Fixture) -> pd.DataFrame:
    """`frame`'s values times each row's period objective weight."""
    weights = _period_objective(fixture)
    factor = frame["period"].astype(int).map(weights)
    return frame.assign(value=frame["value"] * factor)


def _period_weighting(metric: str, slug: str, query: dict[str, Any]) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa's own unweighted value, times each period's objective weight.
        from tests.statistics.oracle import parity_failure, pypsa_statistics

        options = StatisticsQuery(metric=metric, networks=fixture.networks, **query)
        expected = _weighted_by_period(pypsa_statistics(options, fixture), fixture)
        assert parity_failure(frame, expected) is None

    name = metric.replace("_", "-")
    return Divergence(
        slug=f"{name}-period-weighting-{slug}",
        metric=metric,
        fixture="multi_period",
        query=query,
        reason=(
            f"pypsa's `{metric}` leaves each investment period unweighted while "
            "`capex`, `installed_capex` and `opex` multiply it by "
            "`investment_period_weightings['objective']`, so the sum of the "
            "metrics is not the objective on a multi-period network. The "
            "engine weights it like its siblings."
        ),
        documented=documented,
    )


def _system_cost_fom(slug: str, query: dict[str, Any]) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        # pypsa's system cost with its fom part weighted by the period objective.
        import pandas as pd

        from tests.statistics.oracle import parity_failure, pypsa_statistics

        options = StatisticsQuery(
            metric="system_cost", networks=fixture.networks, **query
        )
        system = pypsa_statistics(options, fixture)
        fom_options = options.model_copy(update={"metric": "fom", "groupby_time": None})
        fom = pypsa_statistics(fom_options, fixture)
        unweighted = fom.assign(value=-fom["value"])
        extra = _weighted_by_period(fom, fixture)
        keys = [c for c in system.columns if c != "value"]
        expected = (
            pd.concat([system, unweighted, extra])
            .groupby(keys, dropna=False)["value"]
            .sum(min_count=1)
            .reset_index()
        )
        assert parity_failure(frame, expected) is None

    return Divergence(
        slug=f"system-cost-fom-period-weighting-{slug}",
        metric="system_cost",
        fixture="multi_period",
        query=query,
        reason=(
            "pypsa's `system_cost` adds its unweighted `fom` to the period-weighted "
            "`capex` and `opex` (see `fom-period-weighting`). The engine adds the "
            "weighted `fom`, so it sums to the objective."
        ),
        documented=documented,
    )


# Multi-period cases where the fixture has no fom or overnight cost to weight
# (carrier ccgt) or both sides refuse (no `country` column) agree with pypsa.
_UNWEIGHTED_AGREES = {"carrier-exact", "carrier-regex", "groupby-country"}


def _multi_period_queries(metric: str) -> dict[str, dict[str, Any]]:
    """Each parity case of `metric` on `multi_period` that the weighting changes."""
    # The case queries read carriers off the network, which solving leaves alone.
    stand_in = SimpleNamespace(
        members=(SimpleNamespace(network=multi_period_cost_network()),)
    )
    return {
        case.slug: case.query(stand_in)  # type: ignore[arg-type]
        for case in CASES
        if (case.metric, case.fixture) == (metric, "multi_period")
        and case.slug not in _UNWEIGHTED_AGREES
    }


# The bus carriers of each small fixture, in the order the case builders see
# them: enough to rebuild the case queries without solving a network.
_BUS_CARRIERS = {
    "ac_dc_meshed": ["AC", "DC"],
    "comparison": ["AC", "DC"],
    "storage_hvdc": ["AC"],
    "model_energy": ["electricity-Carrier", "hydrogen-Carrier"],
    "stochastic_network": ["AC"],
    "scigrid_de": ["AC"],
    "multi_period": ["AC", "gas", "H2"],
}

# Curtailment cases that agree with pypsa, per fixture: a carrier filter that
# keeps only assets with a series or a static `p_max_pu` of one kind, and a
# `country` grouper both sides refuse. Every other curtailment case on these
# fixtures differs, since each holds an asset with a static `p_max_pu`.
_SERIES_ONLY_AGREES: dict[str, frozenset[str]] = {
    "ac_dc_meshed": frozenset({"carrier-exact", "carrier-regex"}),
    "comparison": frozenset({"carrier-exact", "carrier-regex"}),
    "model_energy": frozenset({"groupby-country"}),
    "multi_period": frozenset({"groupby-country"}),
    "scigrid_de": frozenset({"carrier-exact", "carrier-regex", "groupby-country"}),
    "storage_hvdc": frozenset({"carrier-exact", "carrier-regex", "groupby-country"}),
    "stochastic_network": frozenset(
        {"carrier-exact", "carrier-regex", "groupby-country"}
    ),
    "eur_validator": frozenset(),
    "carbon_management": frozenset(),
    "empty_ports": frozenset(),
    "dynamic_efficiency": frozenset(),
    "stochastic_costs": frozenset(),
    "stochastic_nominal": frozenset(),
    "price_buses": frozenset(),
}

# The most common generator carrier, which the carrier-filter cases pick.
_GENERATOR_CARRIER = {"model_energy": "load shedding", "multi_period": "ccgt"}

_ENERGY_METRICS = ("energy_balance", "supply", "withdrawal")


def _stand_in(fixture: str) -> Any:
    """What a case builder reads off a fixture: its bus and generator carriers."""
    import pandas as pd

    carriers = pd.Series(_BUS_CARRIERS.get(fixture, ["AC"]))
    buses = SimpleNamespace(static=SimpleNamespace(carrier=carriers))
    generators = SimpleNamespace(
        static={"carrier": pd.Series([_GENERATOR_CARRIER.get(fixture, "wind")])}
    )
    network = SimpleNamespace(
        c=SimpleNamespace(buses=buses), components={"generators": generators}
    )
    return SimpleNamespace(members=(SimpleNamespace(network=network),))


def _curtailment_divergences() -> list[Divergence]:
    found = []
    for case in CASES:
        agrees = _SERIES_ONLY_AGREES.get(case.fixture)
        if case.metric != "curtailment" or agrees is None or case.slug in agrees:
            continue
        if (case.fixture, case.slug) == ("stochastic_network", "groupby-false"):
            continue  # pypsa raises there, held by the stochastic entry
        found.append(
            _curtailment_series_only(
                case.fixture, case.slug, case.query(_stand_in(case.fixture))
            )
        )
    return found


def _regex_divergences() -> list[Divergence]:
    found = []
    for case in CASES:
        if case.metric in _ENERGY_METRICS and case.slug == "bus_carrier-regex":
            query = case.query(_stand_in(case.fixture))
            found.append(
                _bus_carrier_regex(
                    case.metric, case.fixture, query["filters"]["bus_carrier"]
                )
            )
    return found


# -- prices ------------------------------------------------------------------

# Small fixtures whose buses carry a `country` column: on the others a
# `country` grouper is refused by both sides, which is agreement.
_COUNTRY_FIXTURES = {"ac_dc_meshed", "comparison"}
_STOCHASTIC_FIXTURES = {"stochastic_network", "stochastic_nominal", "stochastic_costs"}


def _price_pieces(
    n: Any, weighting: str, bus_carrier: list[str] | None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per-bus `sum(objective * w * price)` and `sum(objective * w)` per period.

    Both are (period x bus), straight from pypsa's own series: the numerators
    and weights of its `prices`, before it adds the periods up.
    """
    prices = n.c.buses.dynamic.marginal_price
    if bus_carrier is not None:
        mask = n.c.buses.static.carrier.isin(bus_carrier)
        prices = prices.loc[:, mask]
    objective = n.snapshot_weightings.objective
    if weighting == "load":
        weights = (
            n.statistics.withdrawal(
                groupby="bus",
                bus_carrier=bus_carrier,
                nice_names=False,
                groupby_time=False,
                drop_zero=False,
                round=0,
            )
            .groupby("bus")
            .sum()
            .T.reindex(prices.columns, axis=1, fill_value=1)
        )
    else:
        weights = prices * 0 + 1
    weights = weights.mul(objective, axis=0)
    return (
        (weights * prices).groupby(level=0).sum(),
        weights.groupby(level=0).sum(),
    )


def _group_keys(n: Any, groupby: list[str] | None, buses: pd.Index) -> pd.DataFrame:
    """The group each bus lands in, one column per grouper (`name` for none)."""
    import pandas as pd

    static = n.c.buses.static
    if groupby is None:
        return pd.DataFrame({"name": buses}, index=buses)
    columns = {
        g: pd.Series(buses, index=buses)
        if g == "name"
        else static[{"bus_carrier": "carrier"}.get(g, g)].reindex(buses)
        for g in groupby
    }
    return pd.DataFrame(columns, index=buses)


def _periods_summed(
    query: dict[str, Any],
) -> Callable[[StatisticsFrame, Fixture], None]:
    """The engine's per-period prices, added up as pypsa adds them."""

    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        from pypsa_app.backend.services.statistics.query import StatisticsFrame
        from tests.statistics.oracle import parity_failure, pypsa_statistics

        n = fixture.members[0].network
        carriers = query.get("filters", {}).get("bus_carrier")
        carriers = [carriers] if isinstance(carriers, str) else carriers
        _, weight = _price_pieces(n, query.get("weighting", "load"), carriers)
        groupby = query.get("groupby") or None
        keys = _group_keys(n, groupby, weight.columns)
        names = list(keys.columns)
        total = weight.stack().rename("b").reset_index()  # noqa: PD013
        total.columns = ["period", "bus", "b"]
        total = total.join(keys, on="bus")
        by_period = frame.frame.merge(
            total.groupby(["period", *names], as_index=False)["b"].sum(),
            on=["period", *names],
        )
        by_period["a"] = by_period["value"] * by_period["b"]
        summed = by_period.groupby(names)[["a", "b"]].sum()
        value = (summed["a"] / summed["b"]).rename("value").reset_index()
        expected = pypsa_statistics(
            StatisticsQuery(metric="prices", networks=fixture.networks, **query),
            fixture,
        )
        engine = StatisticsFrame(value, frame.unit, tuple(names))
        assert parity_failure(engine, expected) is None
        assert "period" in frame.dimensions

    return documented


def _prices_per_period(slug: str, query: dict[str, Any]) -> Divergence:
    return Divergence(
        slug=f"prices-per-period-{slug}",
        metric="prices",
        fixture="multi_period",
        query=query,
        reason=(
            "every sibling time metric (opex, revenue, energy, ...) aggregates "
            "per investment period, but pypsa's `prices` adds all periods' "
            "snapshots into one weighted mean. The engine keeps the period "
            "dimension; the periods' prices combine into pypsa's value with "
            "each period's weight sum."
        ),
        documented=_periods_summed(query),
    )


def _scenario_prices(n: Any, query: dict[str, Any], weighting: str) -> pd.DataFrame:
    """The grouped price per (scenario, group), one scenario at a time.

    Rebuilt from pypsa's own series: each scenario's buses weigh `objective` times
    their withdrawal (`load`; a bus withdrawal does not list counts 1) or
    `objective` alone (`time`), and a group's price is `sum(w * price) / sum(w)`.
    """
    import pandas as pd

    carriers = query.get("filters", {}).get("bus_carrier")
    carriers = [carriers] if isinstance(carriers, str) else carriers
    prices = n.c.buses.dynamic.marginal_price
    static = n.c.buses.static
    if carriers is not None:
        prices = prices.loc[:, static.carrier.reindex(prices.columns).isin(carriers)]
    objective = n.snapshot_weightings.objective
    withdrawn = None
    if weighting == "load":
        withdrawn = (
            n.statistics.withdrawal(
                groupby="bus",
                bus_carrier=carriers,
                nice_names=False,
                groupby_time=False,
                drop_zero=False,
                round=0,
            )
            .groupby(["scenario", "bus"])
            .sum()
        )
    groupby = query.get("groupby") or ["name"]
    rows = []
    for scenario, bus in prices.columns:
        if withdrawn is not None and (scenario, bus) in withdrawn.index:
            weight = withdrawn.loc[(scenario, bus)]
        else:
            weight = pd.Series(1.0, index=prices.index)
        w = objective * weight
        keys = {
            g: bus
            if g == "name"
            else static.loc[(scenario, bus), {"bus_carrier": "carrier"}.get(g, g)]
            for g in groupby
        }
        rows.append(
            {
                "scenario": scenario,
                **keys,
                "a": (w * prices[(scenario, bus)]).sum(),
                "b": w.sum(),
            }
        )
    names = ["scenario", *groupby]
    summed = pd.DataFrame(rows).groupby(names, dropna=True)[["a", "b"]].sum()
    return (summed["a"] / summed["b"]).rename("value").reset_index()


def _price_scenarios(slug: str, fixture: str, query: dict[str, Any]) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        from pypsa_app.backend.services.statistics.query import StatisticsFrame
        from tests.statistics.oracle import parity_failure, pypsa_statistics

        n = fixture.members[0].network
        weighting = query.get("weighting", "load")
        # The engine's own answer: one value per scenario and group, weighted
        # per scenario. On a stochastic network pypsa's load weights are all 1
        # (see the load-weighting entry), so its like-for-like twin is `time`.
        every = _scenario_prices(n, query, weighting)
        assert "scenario" in frame.frame.columns
        engine = StatisticsFrame(every, frame.unit, tuple(frame.dimensions))
        assert parity_failure(engine, frame.frame) is None
        keys = [d for d in every.columns if d not in {"scenario", "value"}]
        # One bus per group on these fixtures, so a group's pypsa price is its
        # scenarios' prices, not weighted by scenario probability.
        twin = _scenario_prices(n, query, "time")
        mean = twin.groupby(keys)["value"].mean().reset_index()
        options = StatisticsQuery(
            metric="prices",
            networks=fixture.networks,
            drop_zero=False,
            **{**query, "weighting": "time"},
        )
        expected = pypsa_statistics(options, fixture)
        assert "scenario" not in expected.columns
        assert (
            parity_failure(StatisticsFrame(mean, frame.unit, tuple(keys)), expected)
            is None
        )

    return Divergence(
        slug=f"prices-stochastic-grouped-{fixture}-{slug}",
        metric="prices",
        fixture=fixture,
        query=query,
        reason=(
            "pypsa's grouped prices on a stochastic network drop the scenario "
            "level and average the scenarios' prices as if they were equally "
            "likely, ignoring the scenario weights, while the ungrouped "
            "prices and every sibling metric keep one value per scenario. "
            "The engine keeps the scenario dimension."
        ),
        documented=documented,
    )


def _price_load_weighting(fixture: str) -> Divergence:
    def documented(frame: StatisticsFrame, fixture: Fixture) -> None:
        import pandas as pd

        from pypsa_app.backend.services.statistics.query import StatisticsFrame
        from tests.statistics.oracle import parity_failure

        n = fixture.members[0].network
        withdrawn = (
            n.statistics.withdrawal(
                groupby="bus",
                nice_names=False,
                groupby_time=False,
                drop_zero=False,
                round=0,
            )
            .groupby(["scenario", "bus"])
            .sum()
        )
        prices = n.c.buses.dynamic.marginal_price
        objective = n.snapshot_weightings.objective
        rows = []
        for scenario, bus in prices.columns:
            if (scenario, bus) in withdrawn.index:
                weight = withdrawn.loc[(scenario, bus)]
            else:
                weight = pd.Series(1.0, index=prices.index)
            w = objective * weight
            value = (w * prices[(scenario, bus)]).sum() / w.sum()
            rows.append((scenario, bus, value))
        expected = pd.DataFrame(rows, columns=["scenario", "name", "value"])
        engine = StatisticsFrame(expected, frame.unit, ("scenario", "name"))
        assert parity_failure(engine, frame.frame) is None

    return Divergence(
        slug=f"prices-stochastic-load-weighting-{fixture}",
        metric="prices",
        fixture=fixture,
        query={},
        reason=(
            "pypsa's load weights are indexed by bus name while a stochastic "
            "network's price columns are (scenario, name), so its `reindex` "
            "finds no bus and every weight falls back to 1: `weighting='load'` "
            "silently means `time`. The engine weights each scenario's bus "
            "by that scenario's own withdrawal."
        ),
        documented=documented,
    )


def _price_divergences() -> list[Divergence]:
    found = []
    for case in CASES:
        if case.metric != "prices":
            continue
        query = case.query(_stand_in(case.fixture))
        refused = "country" in (query.get("groupby") or []) and (
            case.fixture not in _COUNTRY_FIXTURES
        )
        aggregated = query.get("groupby_time") != "none"
        if refused or not aggregated:
            continue
        if case.fixture == "multi_period":
            found.append(_prices_per_period(case.slug, query))
        elif case.fixture in _STOCHASTIC_FIXTURES and query.get("groupby"):
            found.append(_price_scenarios(case.slug, case.fixture, query))
        elif case.fixture == "stochastic_costs" and case.slug == "default":
            found.append(_price_load_weighting(case.fixture))
    return found


DIVERGENCES: list[Divergence] = [
    *(
        _stochastic_groupby_false(m)
        for m in (
            "installed_capacity",
            "optimal_capacity",
            "expanded_capacity",
            "capex",
            "installed_capex",
            "expanded_capex",
            "fom",
            "opex",
            "system_cost",
            "energy_balance",
            "supply",
            "withdrawal",
            "capacity_factor",
            "curtailment",
            "revenue",
            "market_value",
        )
    ),
    *_curtailment_divergences(),
    *_regex_divergences(),
    *_price_divergences(),
    *(
        _period_weighting(m, slug, query)
        for m in ("fom", "overnight_cost")
        for slug, query in _multi_period_queries(m).items()
    ),
    *(
        _system_cost_fom(slug, q)
        for slug, q in _multi_period_queries("system_cost").items()
    ),
    *(
        _nan_empty_port_efficiency(m)
        for m in ("optimal_capacity", "expanded_capacity", "capacity_factor")
    ),
    *(_expanded_storage(f) for f in (*SMALL_FIXTURES, "stochastic_nominal")),
    *(
        _dynamic_efficiency(metric, slug, query)
        for metric in ("installed_capacity", "optimal_capacity")
        for slug, query in FOCUSED_CASES["dynamic_efficiency"].items()
    ),
]


def registered(metric: str, fixture: str, query: dict[str, Any]) -> Divergence | None:
    """The entry for this triple, if any."""
    for entry in DIVERGENCES:
        if (entry.metric, entry.fixture, entry.query) == (metric, fixture, query):
            return entry
    return None
