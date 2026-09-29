"""Agent-session errors shared across modules that would otherwise cycle.

`SubagentSessionError` is raised by both `turn_open.py` (a subagent's own
child session is read-only) and `session_report.py` (it never creates a
report of its own). `turn_open.py` imports `monitors`, which imports `bundle`,
which imports `artifacts`, which imports `session_report` -- so the error
lives here, with no imports of its own into that chain, instead of in either
module that would otherwise import the other.
"""

from typing import Any

from pypsa_app.backend.errors import DomainError, ErrorCode


class SubagentSessionError(DomainError):
    """Refused: a subagent's own child session is read-only outside the
    resume path that carries its monitor's outcome back to the parent, and
    never creates a report of its own."""

    status_code = 409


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
