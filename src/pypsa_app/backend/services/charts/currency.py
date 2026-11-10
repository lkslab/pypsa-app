"""Lettering a chart's money unit with the records' currency.

Records naming one ISO 4217 code letter `currency / MWh` as `EUR / MWh`.
Otherwise the placeholder stays.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.workdir.record import read_stamp

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

PLACEHOLDER: Final = "currency"
_WORD: Final = re.compile(rf"\b{PLACEHOLDER}\b")


def letter_currency(unit: str | None, records: Sequence[Path]) -> str | None:
    """`unit` with `currency` swapped for the code all stamps name, else unchanged."""
    if unit is None or PLACEHOLDER not in unit:
        return unit
    return _WORD.sub(_code(records) or PLACEHOLDER, unit)


def letter_notes(notes: Sequence[str], records: Sequence[Path]) -> list[str]:
    """`notes` with the whole word `currency` lettered like `letter_currency`."""
    if not any(PLACEHOLDER in note for note in notes):
        return list(notes)
    code = _code(records) or PLACEHOLDER
    return [_WORD.sub(code, note) for note in notes]


def _code(records: Sequence[Path]) -> str | None:
    """The one code every stamp names, else None."""
    codes: set[str | None] = set()
    for record in records:
        stamp = read_stamp(record)
        codes.add(stamp.currency if stamp else None)
    if len(codes) != 1:
        return None
    (code,) = codes
    return code or None
