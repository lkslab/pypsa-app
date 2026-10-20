"""Error sanitization for user-facing task responses."""

from pypsa_app.backend.errors import DomainError
from recordstats.errors import RecordStatsError


def sanitize_task_error(exc: Exception) -> str:
    """Return a safe error message for the frontend.

    Only a refusal carries text written for the client, so anything else,
    a database, filesystem or library error included, reads generically.
    """
    if isinstance(exc, DomainError | RecordStatsError):
        return exc.detail
    return "An unexpected error occurred"
