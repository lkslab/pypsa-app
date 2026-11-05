"""Count the console tail's polls, so a test mutates after the reader polled empty."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs import logs
from tests.support.waiting import async_wait_for, wait_for

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    import pytest


class LogPolls:
    """Counts the tail's terminal checks, one per read that found nothing new."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        before: Callable[[uuid.UUID], None] | None = None,
    ) -> None:
        """``before`` runs ahead of each terminal check, to mutate in that gap."""
        self.count = 0
        real = logs._row_terminal

        def _counting(run_id: uuid.UUID) -> bool:
            if before is not None:
                before(run_id)
            terminal = real(run_id)
            self.count += 1
            return terminal

        monkeypatch.setattr(logs, "_row_terminal", _counting)

    def wait(self, polls: int = 1) -> None:
        """Block (in a thread) until the tail has polled ``polls`` times."""
        wait_for(
            lambda: True if self.count >= polls else None,
            timeout=10,
            interval=0.005,
            message=f"the tail never polled {polls} times",
        )

    async def until(self, polls: int = 1) -> None:
        await async_wait_for(
            lambda: True if self.count >= polls else None,
            timeout=10,
            interval=0.005,
            message=f"the tail never polled {polls} times",
        )
