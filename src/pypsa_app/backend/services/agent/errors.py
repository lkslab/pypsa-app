"""Agent-session errors shared across modules."""

from typing import Any

from pypsa_app.backend.errors import ConflictError, ErrorCode


class ReportConflictError(ConflictError):
    """Refused: a save's ``updated_at`` token is missing or stale, answered
    with the ``current`` report so the caller can merge and retry."""

    code = ErrorCode.REPORT_CONFLICT

    def __init__(self, current: dict[str, Any]) -> None:
        super().__init__("The report changed since you read it.")
        self.current = current

    def extras(self) -> dict[str, Any]:
        """The ``current`` report."""
        return {"current": self.current}
