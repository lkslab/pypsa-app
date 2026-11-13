"""Error sanitization for client-facing job failures."""

from pypsa_app.backend.errors import DomainError
from recordstats import RecordStatsError


def sanitize_error(exc: BaseException) -> str:
    """The client-facing text of a job failure.

    Only a refusal carries text written for the client, so anything else,
    a database, filesystem or library error included, reads generically.
    """
    if isinstance(exc, DomainError | RecordStatsError):
        return exc.detail
    return "An unexpected error occurred"
