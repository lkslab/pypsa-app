"""The nine error kinds every client-facing refusal is expressed through."""

import uuid
from enum import StrEnum
from typing import Any, ClassVar

from recordstats import (
    AttributeNotFoundError,
    ComponentNotFoundError,
    CorruptRecordError,
    FlatRecordRequired,
    RecordReadError,
    RecordStatsError,
    StaleRecordError,
    StatisticsQueryError,
)

__all__ = [
    "KINDS",
    "RECORDSTATS_STATUS",
    "BudgetExhaustedError",
    "ConflictError",
    "DomainError",
    "ErrorCode",
    "ForbiddenError",
    "GoneError",
    "NotFoundError",
    "PayloadTooLargeError",
    "PaymentRequiredError",
    "PublishPendingError",
    "TooManyRequestsError",
    "UnauthenticatedError",
    "UnavailableError",
    "UnprocessableError",
    "recordstats_status",
]


class ErrorCode(StrEnum):
    """A refusal the client branches on, sent as `code` beside `detail`."""

    ACCOUNT_PENDING = "account_pending"
    ACCOUNT_DISABLED = "account_disabled"
    WORKFLOW_READY = "workflow_ready"
    WORKFLOW_NOT_READY = "workflow_not_ready"
    REPORT_CONFLICT = "report_conflict"
    OIDC_FAILED = "oidc_failed"
    PROVISIONING_DISABLED = "provisioning_disabled"
    EMAIL_CONFLICT = "email_conflict"
    FILE_FILLING = "file_filling"
    SNAPSHOT_CONFLICT = "snapshot_conflict"
    PUBLISH_PENDING = "publish_pending"
    BUDGET_EXHAUSTED = "budget_exhausted"


class DomainError(Exception):
    """A refusal the client should see, one of the ten kinds below.

    A kind fixes `status_code`. A subclass sets `code` where a client branches
    on the refusal and overrides `extras()` to add keys to the body.
    """

    status_code: ClassVar[int]
    code: ClassVar[ErrorCode | None] = None
    headers: dict[str, str] | None = None

    def __init__(self, detail: str) -> None:
        if type(self) is DomainError:
            msg = "raise a kind, not DomainError"
            raise TypeError(msg)
        self.detail = detail
        super().__init__(detail)

    def extras(self) -> dict[str, Any]:
        """Keys the body carries beyond `detail` and `code`."""
        return {}

    def body(self) -> dict[str, Any]:
        """The JSON body the handler answers with."""
        return {
            "detail": self.detail,
            **({"code": self.code} if self.code else {}),
            **self.extras(),
        }


class UnauthenticatedError(DomainError):
    """The caller is not signed in, or their credentials are not accepted."""

    status_code = 401


class ForbiddenError(DomainError):
    """The caller is known but not allowed to do this."""

    status_code = 403


class NotFoundError(DomainError):
    """A looked-up resource does not exist, or is not the caller's to see."""

    status_code = 404


class ConflictError(DomainError):
    """The request clashes with the current state of the resource."""

    status_code = 409


class GoneError(DomainError):
    """The resource existed and is permanently gone."""

    status_code = 410


class PaymentRequiredError(DomainError):
    """The caller's budget does not cover the request."""

    status_code = 402


class PayloadTooLargeError(DomainError):
    """A streamed upload exceeded the configured size limit."""

    status_code = 413


class UnprocessableError(DomainError):
    """The request is well formed but its content is refused."""

    status_code = 422


class TooManyRequestsError(DomainError):
    """The caller hit a rate limit and may retry after a pause."""

    status_code = 429

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"Too many requests. Try again in {retry_after} seconds.")
        self.retry_after = retry_after
        self.headers = {"Retry-After": str(retry_after)}


class UnavailableError(DomainError):
    """A dependency or feature the request needs is not available."""

    status_code = 503


KINDS: tuple[type[DomainError], ...] = (
    UnauthenticatedError,
    ForbiddenError,
    NotFoundError,
    ConflictError,
    GoneError,
    PaymentRequiredError,
    PayloadTooLargeError,
    UnprocessableError,
    TooManyRequestsError,
    UnavailableError,
)


class BudgetExhaustedError(PaymentRequiredError):
    """A hard-limit wallet has no credit left."""

    code = ErrorCode.BUDGET_EXHAUSTED


class PublishPendingError(ConflictError):
    """A finished run's changes are not in the project snapshot yet."""

    code = ErrorCode.PUBLISH_PENDING

    def __init__(self, detail: str, run_id: uuid.UUID) -> None:
        super().__init__(detail)
        self.run_id = run_id

    def extras(self) -> dict[str, Any]:
        return {"run_id": str(self.run_id)}


# `recordstats` errors carry no HTTP status; the handler reads it from here.
# Subclasses precede their base, since lookup walks the exception's MRO.
RECORDSTATS_STATUS: dict[type[RecordStatsError], int] = {
    StatisticsQueryError: 422,
    CorruptRecordError: 422,
    RecordReadError: 422,
    StaleRecordError: 409,
    ComponentNotFoundError: 404,
    AttributeNotFoundError: 404,
    FlatRecordRequired: 422,
}


def recordstats_status(exc: RecordStatsError) -> int:
    """The HTTP status for `exc`, from its nearest class in `RECORDSTATS_STATUS`."""
    for cls in type(exc).__mro__:
        if cls in RECORDSTATS_STATUS:
            return RECORDSTATS_STATUS[cls]
    return 422
