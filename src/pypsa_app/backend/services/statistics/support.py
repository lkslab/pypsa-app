"""What the map and plots can show of a record, and the refusal for the rest.

The map and plot responses read one flat snapshot axis with no period or
scenario axis, so they refuse a multi-period or stochastic record and point at
the statistics endpoint, which serves both. The output sets and units the map
and plots share live here too. Geometry, component tables, export and the SQL
door never call in here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = [
    "FLOW_OUTPUTS",
    "RESULT_OUTPUTS",
    "UNITS",
    "UnsupportedRecordShapeError",
    "require_flat_record",
]

# A record holding any of these output frames has been solved.
RESULT_OUTPUTS = frozenset({"p_nom_opt", "s_nom_opt", "e_nom_opt", "p", "p0"})

# A record holding either output has dispatch: `p` for one-port members, `p0`
# for branch ports. Deliberately narrower than `RESULT_OUTPUTS` (which also
# covers `*_nom_opt`): "was it dispatched" here, "does it carry an optimized
# nominal value" there.
FLOW_OUTPUTS = frozenset({"p", "p0"})

UNITS: dict[str, str] = {
    "installed_capacity": "MW",
    "optimal_capacity": "MW",
    "expanded_capacity": "MW",
    "capex": "currency",
    "nominal_capacity": "MW",
}

_REFUSAL = (
    "the map and plots show single-period deterministic networks; "
    "ask the statistics endpoint for multi-period or stochastic results"
)


class UnsupportedRecordShapeError(DomainError):
    """The record has a period or scenario axis the map and plots do not show."""

    status_code = 422


def require_flat_record(sql: RecordSQL) -> None:
    """Raise `UnsupportedRecordShapeError` for a multi-period or stochastic record."""
    meta = sql.meta
    if meta.multi_period or meta.stochastic:
        raise UnsupportedRecordShapeError(_REFUSAL)
