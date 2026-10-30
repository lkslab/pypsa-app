"""Carrier colours and nice names as the records declare them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.charts import CarrierStyle
from recordstats import ComponentNotFoundError, open_record

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path


def carrier_styles(
    records: Sequence[Path], names: Collection[str]
) -> dict[str, CarrierStyle]:
    """`color` and `nice_name` of the carriers in `names`, first record wins."""
    wanted = set(names)
    styles: dict[str, CarrierStyle] = {}
    if not wanted:
        return styles
    for path in records:
        with open_record(path) as reader:
            try:
                present = reader.static_columns("Carrier")
            except ComponentNotFoundError:
                continue
            rows = reader.static(
                "Carrier", [c for c in ("color", "nice_name") if c in present]
            )
        colors = rows["color"] if "color" in rows else [None] * len(rows)
        nices = rows["nice_name"] if "nice_name" in rows else [None] * len(rows)
        for name, c, nn in zip(rows["name"], colors, nices, strict=True):
            if name in wanted and name not in styles:
                styles[str(name)] = CarrierStyle(
                    color=str(c) if isinstance(c, str) and c else None,
                    nice_name=str(nn) if isinstance(nn, str) and nn else None,
                )
    return styles
