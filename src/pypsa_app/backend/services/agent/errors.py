"""Agent-session errors shared across modules."""

from typing import Any

from pypsa_app.backend.errors import DomainError, ErrorCode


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


class InvalidTurnArgumentError(DomainError):
    """Refused: a tool argument the assistant sent is out of range."""

    status_code = 422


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


class NoOpenQuestionError(DomainError):
    """Refused: an answer names no question card open on the session's last
    reply (or names one twice), or a message leaves an open card unanswered
    with no text for it."""

    status_code = 409

    def __init__(self, *, unanswered: list[str] | None = None) -> None:
        if unanswered:
            cards = ", ".join(unanswered)
            detail = f"The {cards} card(s) are still unanswered: choose or type a reply"
        else:
            detail = "No open question card to answer in this session"
        super().__init__(detail)


class TurnInProgressError(DomainError):
    """Refused: another message in this session is still streaming."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__("A turn is already running in this session")


class AgentServiceError(DomainError):
    """The assistant cannot be built: no model configured, or a missing session."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class TurnGoneError(DomainError):
    """Refused: the turn's row no longer exists, so the agent stops pushing."""

    status_code = 410

    def __init__(self) -> None:
        super().__init__("Turn not found")
