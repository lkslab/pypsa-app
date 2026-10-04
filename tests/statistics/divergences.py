"""The strict registry of where the engine deliberately differs from pypsa.

An entry names a (metric, fixture, query) triple the engine answers
differently from pypsa's `n.statistics`, and why. `test_parity` skips exactly
these triples. `test_divergences` holds each entry to the engine's documented
value and fails once pypsa agrees (or stops raising), so an entry never
outlives the pypsa behaviour it records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.statistics.query import StatisticsQuery
from tests.statistics.cases import FOCUSED_CASES
from tests.statistics.fixtures import SMALL_FIXTURES

if TYPE_CHECKING:
    from collections.abc import Callable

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
        from pypsa_app.backend.services.statistics.engine import compute_statistics
        from pypsa_app.backend.services.statistics.query import StatisticsQuery

        by_name = compute_statistics(
            StatisticsQuery(metric=metric, networks=fixture.networks, groupby=["name"]),
            fixture.records,
        )
        assert frame.dimensions == ("component", "scenario", "name")
        assert frame.frame.equals(by_name.frame)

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


DIVERGENCES: list[Divergence] = [
    *(
        _stochastic_groupby_false(m)
        for m in ("installed_capacity", "optimal_capacity", "expanded_capacity")
    ),
    *(_nan_empty_port_efficiency(m) for m in ("optimal_capacity", "expanded_capacity")),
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
