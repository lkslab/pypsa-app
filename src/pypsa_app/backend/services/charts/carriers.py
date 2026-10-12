"""Carrier colours and nice names as the records declare them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.record import ComponentNotFoundError
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.charts.spec import CarrierStyle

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
        with record_sql(path) as sql:
            try:
                view = sql.static("Carrier")
            except ComponentNotFoundError:
                continue
            columns = sql.static_columns("Carrier")
            color = "color" if "color" in columns else "NULL"
            nice = "nice_name" if "nice_name" in columns else "NULL"
            # view and column names are internal, never caller input
            statement = (
                f"SELECT name, {color} AS color, {nice} AS nice_name FROM {view}"  # noqa: S608
            )
            rows = sql.query(statement)
        for name, c, nn in zip(
            rows["name"], rows["color"], rows["nice_name"], strict=True
        ):
            if name in wanted and name not in styles:
                styles[str(name)] = CarrierStyle(
                    color=str(c) if isinstance(c, str) and c else None,
                    nice_name=str(nn) if isinstance(nn, str) and nn else None,
                )
    return styles
