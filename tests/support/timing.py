"""A fake monotonic clock and a `Timing` built on it, for tests that must not sleep."""

from __future__ import annotations

import asyncio
from dataclasses import fields
from typing import TYPE_CHECKING

from pypsa_app.worker.timing import Timing

if TYPE_CHECKING:
    import pytest

# Held before any test patches `asyncio.sleep`, so `FakeClock.sleep` can still yield.
_real_sleep = asyncio.sleep


class FakeClock:
    """A monotonic clock moved by `advance` and by every `sleep`."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Move the clock forward by ``seconds`` and yield to the loop once."""
        self.now += seconds
        await _real_sleep(0)

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def install(self, monkeypatch: pytest.MonkeyPatch, module: str) -> None:
        """Run ``module``'s `time` on this clock, and `asyncio.sleep` too,
        process-wide for the test."""
        monkeypatch.setattr(f"{module}.asyncio.sleep", self.sleep)
        monkeypatch.setattr(f"{module}.time", self)


def fast_timing(clock: FakeClock | None = None, **overrides: object) -> Timing:
    """A `Timing` on ``clock`` with every interval 0.0 unless overridden."""
    clock = clock or FakeClock()
    values: dict[str, object] = {
        f.name: (0.0 if f.type == "float" else (0.0, 0.0))
        for f in fields(Timing)
        if f.name not in {"monotonic", "sleep"}
    }
    values.update(monotonic=clock.monotonic, sleep=clock.sleep)
    values.update(overrides)
    return Timing(**values)  # type: ignore[arg-type]
