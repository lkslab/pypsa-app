"""A scripted `PushSink` for the agent's pusher and job tests."""

from collections.abc import Callable

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.agent.push import PushFailed, PushGone

Behavior = Callable[[PushBatch, int], PushAck | None]


class FakeSink:
    """Records every batch it is offered and acks through `behavior`.

    `behavior(batch, attempt)` returns the ack, or None for the default (hold
    everything up to the batch's last seq, no cancel); it may raise `PushFailed`
    or `PushGone`.
    """

    def __init__(self, behavior: Behavior | None = None) -> None:
        self.batches: list[PushBatch] = []
        self._behavior = behavior
        self.top = 0

    async def push(self, batch: PushBatch) -> PushAck:
        self.batches.append(batch)
        if self._behavior is not None:
            ack = self._behavior(batch, len(self.batches))
            if ack is not None:
                return ack
        if batch.events:
            self.top = max(self.top, batch.events[-1].seq)
        return PushAck(acked_seq=self.top, cancel=False)

    @property
    def events(self) -> list[tuple[int, str]]:
        """Every distinct (seq, event) delivered, in seq order."""
        seen = {e.seq: e.event for b in self.batches for e in b.events}
        return sorted(seen.items())

    @property
    def final(self) -> str | None:
        finals = [b.final for b in self.batches if b.final is not None]
        return finals[-1] if finals else None


def failing(times: int) -> Behavior:
    """Fail the first `times` pushes with `PushFailed`."""

    def behavior(batch: PushBatch, attempt: int) -> PushAck | None:
        if attempt <= times:
            msg = "down"
            raise PushFailed(msg)
        return None

    return behavior


def gone(batch: PushBatch, attempt: int) -> PushAck | None:
    msg = "gone"
    raise PushGone(msg)
