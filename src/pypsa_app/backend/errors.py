"""The one exception type every client-facing refusal is expressed through."""


class DomainError(Exception):
    """A refusal the client should see. Subclasses set status_code."""

    status_code: int = 400

    def __init__(self, detail: str, *, status_code: int | None = None) -> None:
        self.detail = detail
        if status_code is not None:
            self.status_code = status_code
        super().__init__(detail)
