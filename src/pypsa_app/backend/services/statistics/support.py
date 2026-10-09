"""The record shapes the statistics layer can serve, and the refusal for the rest.

Metrics, frames, map source values and plots read one flat snapshot axis with
one set of weightings. A multi-period or stochastic record carries a second
axis they do not model yet, so they refuse it instead of summing across it.
Geometry, component tables, export and the SQL door never call in here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = ["UnsupportedRecordShapeError", "require_flat_record"]

_REFUSAL = (
    "statistics for {shape} networks are not available yet; "
    "they arrive with the statistics engine"
)


class UnsupportedRecordShapeError(DomainError):
    """The record has a period or scenario axis the statistics cannot read yet."""

    status_code = 422


def require_flat_record(sql: RecordSQL) -> None:
    """Raise `UnsupportedRecordShapeError` for a multi-period or stochastic record."""
    meta = sql.meta
    if meta.multi_period:
        raise UnsupportedRecordShapeError(_REFUSAL.format(shape="multi-period"))
    if meta.stochastic:
        raise UnsupportedRecordShapeError(_REFUSAL.format(shape="stochastic"))
