"""The groupers a statistic can group by, as SQL over the asset-port rows.

Each grouper is one SQL expression over two aliases: `p`, the asset-port rows
(`stat_ports` or a relation carrying its columns) and `b`, the buses' static
view joined on the port's bus. The registry is closed: pypsa's built-in
groupers plus the app's own, with no fallthrough to an arbitrary static
column and no callables.

A NULL key drops the row, as pandas' `groupby` does with `dropna`.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["GROUPERS", "SECTOR_TABLE", "Grouper", "known_groupers"]


@dataclass(frozen=True)
class Grouper:
    """One groupable dimension.

    `sql` is an expression over `p` and `b`. `bus_column` is the Bus static
    column it reads through `b`, which a record may not carry.
    """

    name: str
    sql: str
    bus_column: str | None = None


# The app's sector grouper reads the port's bus carrier through this ordered
# table, first match wins. The patterns are matched anywhere in the carrier.
SECTOR_TABLE: tuple[tuple[str, str], ...] = (
    ("^(AC|DC|low voltage)$", "electricity"),
    ("heat", "heat"),
    ("^H2", "hydrogen"),
    ("gas|biogas", "gas"),
    ("co2", "carbon"),
    ("oil|methanol|kerosene|naphtha|NH3", "fuels"),
    ("battery", "electricity"),
)
_SECTOR_OTHER = "other"


def _sector_sql() -> str:
    whens = " ".join(
        f"WHEN regexp_matches(p.bus_carrier, '{pattern}') THEN '{sector}'"
        for pattern, sector in SECTOR_TABLE
    )
    return f"CASE {whens} ELSE '{_SECTOR_OTHER}' END"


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
        Grouper("sector", _sector_sql()),
    )
}


def known_groupers() -> list[str]:
    """Every grouper name a query may group by, sorted."""
    return sorted(GROUPERS)
