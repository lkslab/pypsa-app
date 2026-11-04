"""A recording callback sender for tests."""

from pypsa_app.backend.services.runs import callback
from pypsa_app.backend.services.runs.callback import PendingCallback


class RecordingSender:
    """Records callbacks instead of sending them."""

    def __init__(self) -> None:
        self.sent: list[PendingCallback] = []
        self.awaited: list[PendingCallback] = []

    def send_pending(self, pending: PendingCallback | None) -> None:
        if pending is not None:
            self.sent.append(pending)

    async def send_async(self, pending: PendingCallback) -> None:
        self.awaited.append(pending)


def record_callbacks() -> RecordingSender:
    """Install a recording sender for the test and return it."""
    recorder = RecordingSender()
    callback.sender.install(recorder)
    return recorder
