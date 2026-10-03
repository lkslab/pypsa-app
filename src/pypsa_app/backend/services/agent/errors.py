"""Agent-session errors shared across modules."""

from typing import Any

from pypsa_app.backend.errors import DomainError, ErrorCode


class ReportNotInProjectError(DomainError):
    """Refused: a session-creation ``report_id`` names a row outside the
    target project, or no row at all -- the two look identical to the
    caller, so a report id never leaks across projects."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Report not found")


class NoSessionReportError(DomainError):
    """Refused: the session has no report yet, so there is nothing to read."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("No report yet")


class ReportConflictError(DomainError):
    """Refused: a save's ``updated_at`` token is missing or stale, answered
    with the ``current`` report so the caller can merge and retry."""

    status_code = 409
    code = ErrorCode.REPORT_CONFLICT

    def __init__(self, current: dict[str, Any]) -> None:
        super().__init__("The report changed since you read it.")
        self.current = current

    def body(self) -> dict[str, Any]:
        """The coded body plus the ``current`` report."""
        return {**super().body(), "current": self.current}


class ReportSnippetNotFoundError(DomainError):
    """Refused: an edit's ``old_string`` matches nothing in the report."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("old_string not found in the report")


class ReportSnippetNotUniqueError(DomainError):
    """Refused: an edit's ``old_string`` matches more than once."""

    status_code = 422

    def __init__(self, count: int) -> None:
        super().__init__(
            f"old_string is not unique in the report ({count} matches), "
            "add more context"
        )
