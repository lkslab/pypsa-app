"""The groupers a statistic can group by, as SQL over the asset-port rows.

Each grouper is one SQL expression over two aliases: `p`, the asset-port rows
(`stat_ports` or a relation carrying its columns) and `b`, the buses' static
view joined on the port's bus. The registry is closed: every grouper is one
of pypsa's own built-ins, with no fallthrough to an arbitrary static column
and no callables.

A NULL key drops the row, as pandas' `groupby` does with `dropna`.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["GROUPERS", "Grouper", "known_groupers"]


@dataclass(frozen=True)
class Grouper:
    """One groupable dimension.

    `sql` is an expression over `p` and `b`. `bus_column` is the Bus static
    column it reads through `b`, which a record may not carry.
    """

    name: str
    sql: str
    bus_column: str | None = None


GROUPERS: dict[str, Grouper] = {
    g.name: g
    for g in (
        Grouper("bus", "p.bus"),
        Grouper("bus_carrier", "p.bus_carrier"),
        Grouper("carrier", "p.carrier"),
        Grouper("country", "b.country", bus_column="country"),
        Grouper("location", "b.location", bus_column="location"),
        Grouper("name", "p.name"),
        Grouper("unit", "b.unit", bus_column="unit"),
    )
}


def known_groupers() -> list[str]:
    """Every grouper name a query may group by, sorted."""
    return sorted(GROUPERS)
