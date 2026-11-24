"""The compare catalogue: which charts a set of members can draw side by side."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery
from pypsa_app.backend.services.charts.catalogue import loaded_carriers

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pypsa_app.backend.schemas.catalogue import RecordProfile, SkipReason

MIN_MEMBERS = 2
MAX_MEMBERS = 12


@dataclass(frozen=True)
class ComparedMember:
    """One member of a comparison: its record, labels and profile."""

    id: str
    label: str
    scenario: str | None
    horizon: str | None
    profile: RecordProfile


@dataclass(frozen=True)
class CompareEntry:
    """One compare catalogue entry: its identity and how it is built."""

    slug: str
    title: str
    role: str
    build: Callable[[Sequence[ComparedMember]], CompareChart | SkipReason]


def _natural(text: str) -> list[tuple[int, int, str]]:
    """Sort key that orders digit runs numerically."""
    return [
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in re.split(r"(\d+)", text)
        if part
    ]


def _mixed(members: Sequence[ComparedMember]) -> bool:
    scenarios = {m.scenario for m in members}
    horizons = {m.horizon for m in members}
    return len(scenarios) > 1 and len(horizons) > 1


def _ordered(members: Sequence[ComparedMember]) -> list[ComparedMember]:
    """Member order, or horizon-major when scenarios and horizons both vary."""
    if not _mixed(members):
        return list(members)
    return sorted(members, key=lambda m: _natural(m.horizon or ""))


def _chart(
    members: Sequence[ComparedMember],
    form: str,
    *,
    facets: bool = False,
    **query: object,
) -> CompareChart:
    ordered = _ordered(members)
    return CompareChart(
        source="compare",
        form=form,
        query=CompareQuery(**query),
        networks=[m.id for m in ordered],
        labels={m.id: m.label for m in ordered},
        facet="horizon" if facets and _mixed(members) else None,
    )


def _scorecard(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    return _chart(members, "scorecard")


def _total_system_cost(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    return _chart(members, "stacked", facets=True, metric="system_cost", by="cost_type")


def _system_cost_change(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    return _chart(members, "delta", facets=True, metric="system_cost", by="sector")


def _emissions(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    if not all(m.profile.atmosphere or m.profile.emission_factors for m in members):
        return "NO_EMISSIONS"
    return _chart(members, "stacked", facets=True, metric="emissions", by="sector")


def _electricity(members: Sequence[ComparedMember]) -> str | None:
    """The first member's electricity carrier, None unless every member has one."""
    if not all(m.profile.electricity for m in members):
        return None
    return members[0].profile.electricity


def _power_capacity(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    carrier = _electricity(members)
    if carrier is None:
        return "NO_ELECTRICITY"
    return _chart(
        members,
        "stacked",
        facets=True,
        metric="optimal_capacity",
        by="carrier",
        bus_carrier=carrier,
    )


def _generation_mix(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    carrier = _electricity(members)
    if carrier is None:
        return "NO_ELECTRICITY"
    return _chart(
        members,
        "stacked",
        facets=True,
        metric="supply",
        by="carrier",
        bus_carrier=carrier,
        relative="share",
    )


def _storage(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    if not any(m.profile.storage_carriers for m in members):
        return "NO_STORAGE"
    return _chart(
        members,
        "stacked",
        facets=True,
        metric="optimal_capacity",
        by="carrier",
        storage=True,
    )


def _loaded_in(member: ComparedMember, name: str) -> bool:
    return name in loaded_carriers(member.profile)


def _mean_prices(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    first, *rest = members
    loaded = loaded_carriers(first.profile)
    common = [name for name in loaded if all(_loaded_in(m, name) for m in rest)]
    if not common:
        return "NO_LOAD"
    return _chart(
        members, "dots", metric="prices", by="bus_carrier", bus_carrier=common
    )


COMPARE_ENTRIES: tuple[CompareEntry, ...] = (
    CompareEntry(
        "scorecard",
        "Scorecard",
        "The members' headline numbers in one table.",
        _scorecard,
    ),
    CompareEntry(
        "total-system-cost",
        "Total system cost",
        "What each member costs in total and which cost types make it up.",
        _total_system_cost,
    ),
    CompareEntry(
        "system-cost-change",
        "System cost change",
        "How each member's cost differs from the reference, by sector.",
        _system_cost_change,
    ),
    CompareEntry(
        "emissions-by-sector",
        "Emissions by sector",
        "Which sectors emit in each member.",
        _emissions,
    ),
    CompareEntry(
        "power-capacity-mix",
        "Power capacity mix",
        "Which carriers provide the electricity capacity in each member.",
        _power_capacity,
    ),
    CompareEntry(
        "electricity-generation-mix",
        "Electricity generation mix",
        "Each carrier's share of the electricity generated in each member.",
        _generation_mix,
    ),
    CompareEntry(
        "storage-capacity",
        "Storage capacity",
        "How much energy each member can store, by carrier.",
        _storage,
    ),
    CompareEntry(
        "mean-prices",
        "Mean prices",
        "What each energy carrier is worth on average in each member.",
        _mean_prices,
    ),
)


def _whole_skip(members: Sequence[ComparedMember]) -> SkipReason | None:
    if len(members) < MIN_MEMBERS:
        return "FEW_MEMBERS"
    if len(members) > MAX_MEMBERS:
        return "TOO_MANY_MEMBERS"
    if not all(m.profile.solved for m in members):
        return "UNSOLVED"
    if any(m.profile.stochastic for m in members):
        return "STOCHASTIC"
    return None


def compare_catalogue(members: Sequence[ComparedMember]) -> list[CatalogueEntry]:
    """Every compare entry over `members`, drawn or skipped, in display order."""
    whole = _whole_skip(members)
    entries = []
    for entry in COMPARE_ENTRIES:
        built = whole or entry.build(members)
        head = {"slug": entry.slug, "title": entry.title, "role": entry.role}
        if isinstance(built, str):
            entries.append(CatalogueEntry(**head, skipped=built))
        else:
            entries.append(CatalogueEntry(**head, definition=built))
    return entries
