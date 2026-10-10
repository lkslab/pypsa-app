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


class NotLastReplyError(DomainError):
    """Refused: the target is not the session's active last reply, so it is
    superseded, mid-thread or frozen behind a newer prompt."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__("Only the last reply can be regenerated or switched")


class UnknownVersionError(DomainError):
    """Refused: the version index is outside the reply's completed versions."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("No such version of this reply")


class TurnInProgressError(DomainError):
    """Refused: another message in this session is still streaming."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__("A turn is already running in this session")


class DecisionError(DomainError):
    """The agent service could not produce a decision: emulation failed, the
    service is unreachable, or the request was malformed. The detail is
    client-facing."""

    status_code = 502


class AgentServiceError(DomainError):
    """Error communicating with the agent service."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class TurnGoneError(DomainError):
    """Refused: the turn's row no longer exists, so the agent stops pushing."""

    status_code = 410

    def __init__(self) -> None:
        super().__init__("Turn not found")
