"""The technology table: technology-data rows sorted into the families the
technology cost chart compares, with each row's input carrier, the rules from
a network's carriers to rows, and the unit typos read past.

Drafted once per technology-data version by the decision model
(`scripts/draft_technology_table.py`), reviewed by hand and checked in as
`technology_table.json`: nothing asks a model when the chart is drawn.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "BASELINE_FAMILY",
    "CapacityUnit",
    "Family",
    "TechnologyRow",
    "TechnologyTable",
    "capacity_unit",
    "technology_table",
]

_TABLE = Path(__file__).with_name("technology_table.json")
# The family drawn without a network when nothing chose one.
BASELINE_FAMILY = "firm_power"
# A suffix follows an underscore, or is one of the two the data writes bare
# (`EUR/kWel`); `EUR/kWh` is energy, not capacity.
_UNIT = re.compile(r"^EUR/(k|M)W(?:_([A-Za-z0-9]+)|(el|th))?(?:,|$)")
# What a capacity unit's suffix names; any other suffix is a product the row
# makes (`kW_MeOH`), so its own output.
_SUFFIXES = {
    "e": "electricity",
    "el": "electricity",
    "th": "heat",
    "CH4": "gas",
    "H2": "hydrogen",
}


@dataclass(frozen=True)
class Family:
    """One trade-off the chart compares: its rows are priced per kW of
    `output`, the others measured against `reference`."""

    id: str
    title: str
    output: str
    reference: str
    description: str
    shown: tuple[str, ...]
    """The rows drawn when no network says which it has, reference first."""
    note: str | None = None
    """What the chart says about the family's rows the cost table lacks."""


@dataclass(frozen=True)
class TechnologyRow:
    family: str
    input: str | None
    """The carrier the row takes in, None when it burns or buys nothing."""


@dataclass(frozen=True)
class TechnologyTable:
    version: str
    families: dict[str, Family]
    rows: dict[str, TechnologyRow]
    unit_aliases: dict[str, str]
    rules: tuple[tuple[re.Pattern[str], str], ...]

    def row_of(self, carrier: str) -> str | None:
        """The technology-data row a network carrier is priced by, if the
        table sorts it into a family."""
        for pattern, replacement in self.rules:
            if pattern.match(carrier):
                row = pattern.sub(replacement, carrier)
                return row if row in self.rows else None
        return carrier if carrier in self.rows else None

    def found(self, carriers: Iterable[str]) -> dict[str, list[str]]:
        """The rows `carriers` are priced by, by family, each row once, in the
        order its carriers come."""
        out: dict[str, list[str]] = {}
        for carrier in carriers:
            row = self.row_of(carrier)
            if row is None:
                continue
            rows = out.setdefault(self.rows[row].family, [])
            if row not in rows:
                rows.append(row)
        return out

    def comparable(self, carriers: Iterable[str]) -> dict[str, list[str]]:
        """The families with two rows or more among `carriers`: what the cost
        chart can compare in a network."""
        return {k: v for k, v in self.found(carriers).items() if len(v) >= 2}  # noqa: PLR2004


@dataclass(frozen=True)
class CapacityUnit:
    scale: float
    """Its factor to per kW (1/1000 for per MW)."""
    carrier: str | None
    """The carrier its suffix names, None for a bare `EUR/kW`."""
    alias: str | None
    """The unit read in its place when the source's is a known typo."""


def capacity_unit(raw: str, aliases: dict[str, str]) -> CapacityUnit | None:
    """`EUR/kW_th` -> per kW of heat; `EUR/MW_CH4` -> per kW of gas (/1000);
    None for anything that is not a cost per unit of capacity."""
    unit = aliases.get(raw, raw)
    match = _UNIT.match(unit)
    if match is None:
        return None
    suffix = match.group(2) or match.group(3)
    return CapacityUnit(
        scale=1 / 1000 if match.group(1) == "M" else 1.0,
        carrier=_SUFFIXES.get(suffix, suffix) if suffix else None,
        alias=unit if unit != raw else None,
    )


@cache
def technology_table() -> TechnologyTable:
    raw = json.loads(_TABLE.read_text())
    return TechnologyTable(
        version=raw["version"],
        families={
            key: Family(
                id=key,
                title=value["title"],
                output=value["output"],
                reference=value["reference"],
                description=value["description"],
                shown=tuple(value["shown"]),
                note=value.get("note"),
            )
            for key, value in raw["families"].items()
        },
        rows={
            name: TechnologyRow(family=row["family"], input=row["input"])
            for name, row in raw["rows"].items()
        },
        unit_aliases=dict(raw["unit_aliases"]),
        rules=tuple(
            (re.compile(pattern), replacement)
            for pattern, replacement in raw["carrier_rules"]
        ),
    )
