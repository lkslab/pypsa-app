"""The base error of the executor seam, shared by the policy and the executors."""


class ExecutorError(Exception):
    """Base error the executor seam raises; `detail` is model-facing text."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail
