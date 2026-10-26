"""Lettering a chart's money unit with the records' currency.

pypsa labels every cost `currency` (`recordstats` passes that through: it
knows no workflows). A record converted from a workflow's output carries the
model's ISO code in its stamp (`kernel.record.ConversionStamp.currency`),
and a chart over records that all name the same one letters its unit with
it: `currency` reads `EUR`, `currency / MWh` reads `EUR / MWh`. Records that
disagree, or any without a currency (an upload, a workflow's own record),
leave the placeholder as it is.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.kernel.record import read_stamp

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

# pypsa's placeholder, as a whole word: `currency / MWh` keeps its slash.
PLACEHOLDER: Final = "currency"
_WORD: Final = re.compile(rf"\b{PLACEHOLDER}\b")


def records_currency(records: Sequence[Path]) -> str | None:
    """The one currency every record's stamp names; `None` when any names none
    or they disagree."""
    codes: set[str] = set()
    for record in records:
        stamp = read_stamp(record)
        if stamp is None or stamp.currency is None:
            return None
        codes.add(stamp.currency)
    return codes.pop() if len(codes) == 1 else None


def priced(unit: str | None, records: Sequence[Path]) -> str | None:
    """`unit` with pypsa's `currency` placeholder lettered as the records'
    currency when they agree on one; any other unit passes through."""
    if unit is None or PLACEHOLDER not in unit:
        return unit
    code = records_currency(records)
    return unit if code is None else _WORD.sub(code, unit)
