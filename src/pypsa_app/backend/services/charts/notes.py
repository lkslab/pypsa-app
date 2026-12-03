"""Carrier references in chart notes: raw ids the client labels with its own names."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

_REF = re.compile(r"\{(?:carrier|bus_carrier):([^{}]*)\}")


def carrier_ref(
    name: str, dimension: Literal["carrier", "bus_carrier"] = "carrier"
) -> str:
    """The token for carrier `name` in a note, which the client labels."""
    return f"{{{dimension}:{name}}}"


def plain_notes(notes: Sequence[str]) -> list[str]:
    """`notes` with each `carrier_ref` token replaced by its raw id."""
    return [_REF.sub(r"\1", note) for note in notes]
