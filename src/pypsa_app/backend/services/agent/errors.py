"""Agent-session errors shared across modules."""

from pypsa_app.backend.errors import DomainError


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
