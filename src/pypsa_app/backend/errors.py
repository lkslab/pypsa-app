"""The one exception type every client-facing refusal is expressed through."""


class DomainError(Exception):
    """A refusal the client should see. Subclasses set status_code."""

    status_code: int = 400

    def __init__(self, detail: str, *, status_code: int | None = None) -> None:
        self.detail = detail
        if status_code is not None:
            self.status_code = status_code
        super().__init__(detail)


class RegistrationError(DomainError):
    """A directory or network file was refused for registration.

    Not an HTTPException, since this also runs from the CLI and from a
    background flow, where that would surface as an opaque unexpected error.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class UnsupportedSourceError(DomainError):
    """A file's extension is not one of the accepted network source formats."""

    status_code = 422


class PayloadTooLargeError(DomainError):
    """A streamed upload exceeded the configured size limit."""

    status_code = 413


class TaskBackendUnavailableError(DomainError):
    """A background flow could not be submitted during a Prefect startup window."""

    status_code = 503


class SharingDisabledError(DomainError):
    """A project tried to turn on instance-wide visibility while the instance
    has sharing disabled."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("Instance-wide visibility is disabled on this instance")
