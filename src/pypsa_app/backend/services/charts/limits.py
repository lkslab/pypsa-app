"""The most rows a chart's statistics result may have before it must be narrowed,
and the most panels a facet may draw.
"""

from __future__ import annotations

from pypsa_app.backend.errors import UnprocessableError

MAX_ROWS = 100_000
MAX_PANELS = 9


def require_within_row_limit(rows: int) -> None:
    """Raise `UnprocessableError` when a result of `rows` rows is above `MAX_ROWS`."""
    if rows > MAX_ROWS:
        msg = (
            f"the result has {rows} rows, above the {MAX_ROWS} limit; "
            "group or filter it further"
        )
        raise UnprocessableError(msg)
