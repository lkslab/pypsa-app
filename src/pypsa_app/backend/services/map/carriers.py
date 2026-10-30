"""The bus carrier a map request resolves to and its transmission carriers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from recordstats import RecordReader

__all__ = ["resolve_bus_carrier", "resolve_carrier", "transmission_carriers"]


def resolve_bus_carrier(names: Sequence[str], requested: str | None) -> str:
    """Resolve `requested` against `names`, defaulting to `"AC"` else the first name."""
    if requested is None:
        return "AC" if "AC" in names else names[0]
    if requested in names:
        return requested
    msg = f"Carrier '{requested}' has no buses"
    raise NotFoundError(msg)


def resolve_carrier(reader: RecordReader, requested: str | None) -> str | None:
    """The requested or default bus carrier, `None` for a record with no bus carrier."""
    if "Bus" not in reader.components:
        return None
    names = reader.carriers()
    if not names:
        return None
    return resolve_bus_carrier(names, requested)


def transmission_carriers(reader: RecordReader, resolved: str) -> list[str]:
    """The own carriers of `resolved`'s transmission branches, unset ones skipped."""
    branches = reader.transmission_branches(resolved)
    has_carrier = {
        c: "carrier" in reader.static_columns(c) for c in branches["component"].unique()
    }
    kept = branches[branches["component"].map(has_carrier).astype(bool)]
    return sorted(c for c in kept["carrier"].dropna().unique() if c)
