"""`inloop.drive` with fake begin, sink and run callables: every way a job settles."""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace

import pytest

from pypsa_app.backend.inloop import JobSignals, Outcomes, drive

WAIT = 5.0


class FakeSink:
    def __init__(self) -> None:
        self.gone = asyncio.Event()
        self.finished: list[str] = []
        self.closed = 0

    async def finish(self, outcome: str) -> None:
        self.finished.append(outcome)

    async def aclose(self) -> None:
        self.closed += 1


OUTCOMES = Outcomes(error="error", drain="drain", cancel=lambda: "cancel")


def _signals() -> JobSignals:
    return JobSignals(cancel=asyncio.Event(), stop=asyncio.Event())


def _job() -> SimpleNamespace:
    return SimpleNamespace(ref_id=uuid.uuid4())


async def _drive(sink: FakeSink, run, signals: JobSignals | None = None) -> None:
    async def begin(_ref: uuid.UUID) -> str:
        return "begun"

    await drive(
        _job(),
        signals or _signals(),
        kind="fake",
        begin=begin,
        sink=lambda _b: sink,
        run=run,
        outcomes=OUTCOMES,
    )


async def test_begin_none_finishes_nothing_and_builds_no_sink() -> None:
    built: list[str] = []

    async def begin(_ref: uuid.UUID) -> None:
        return None

    async def run(_b, _s, _sig) -> str:
        raise AssertionError("run must not start")

    await drive(
        _job(),
        _signals(),
        kind="fake",
        begin=begin,
        sink=lambda b: built.append(b),
        run=run,
        outcomes=OUTCOMES,
    )
    assert built == []


async def test_run_outcome_is_settled_and_sink_closed() -> None:
    sink = FakeSink()

    async def run(_b, _s, _sig) -> str:
        return "done"

    await _drive(sink, run)
    assert sink.finished == ["done"]
    assert sink.closed == 1


async def test_raising_run_settles_error_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = FakeSink()

    async def run(_b, _s, _sig) -> str:
        raise RuntimeError("boom")

    with caplog.at_level(logging.ERROR, logger="pypsa_app.backend.inloop"):
        await _drive(sink, run)
    assert sink.finished == ["error"]
    assert sink.closed == 1
    record = next(r for r in caplog.records if r.getMessage() == "fake job failed")
    assert record.exc_info is not None
    assert record.exc_info[1].args == ("boom",)


async def test_cancel_flag_settles_cancel_outcome() -> None:
    sink = FakeSink()
    signals = _signals()
    started = asyncio.Event()

    async def run(_b, _s, _sig) -> str:
        started.set()
        await asyncio.Event().wait()  # parked until the test cancels it
        return "done"

    driver = asyncio.create_task(_drive(sink, run, signals))
    await asyncio.wait_for(started.wait(), WAIT)
    signals.cancel.set()
    await asyncio.wait_for(driver, WAIT)
    assert sink.finished == ["cancel"]
    assert sink.closed == 1


async def test_gone_sink_finishes_nothing() -> None:
    sink = FakeSink()
    started = asyncio.Event()

    async def run(_b, _s, _sig) -> str:
        started.set()
        await asyncio.Event().wait()  # parked until the test cancels it
        return "done"

    driver = asyncio.create_task(_drive(sink, run))
    await asyncio.wait_for(started.wait(), WAIT)
    sink.gone.set()
    await asyncio.wait_for(driver, WAIT)
    assert sink.finished == []
    assert sink.closed == 1


async def test_cancelled_driver_settles_drain_and_reraises() -> None:
    sink = FakeSink()
    started = asyncio.Event()

    async def run(_b, _s, _sig) -> str:
        started.set()
        await asyncio.Event().wait()  # parked until the test cancels it
        return "done"

    driver = asyncio.create_task(_drive(sink, run))
    await asyncio.wait_for(started.wait(), WAIT)
    driver.cancel()
    with pytest.raises(asyncio.CancelledError):
        await driver
    assert sink.finished == ["drain"]
    assert sink.closed == 1


async def test_run_ending_cancelled_settles_error_without_exc_info(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = FakeSink()

    async def run(_b, _s, _sig) -> str:
        raise asyncio.CancelledError

    with caplog.at_level(logging.ERROR, logger="pypsa_app.backend.inloop"):
        await _drive(sink, run)
    assert sink.finished == ["error"]
    assert sink.closed == 1
    record = next(r for r in caplog.records if r.getMessage() == "fake job failed")
    assert record.exc_info is None


async def test_cancel_during_terminal_finish_settles_drain_and_reraises() -> None:
    blocked = asyncio.Event()

    class BlockingSink(FakeSink):
        async def finish(self, outcome: str) -> None:
            if not self.finished:
                self.finished.append(outcome)
                blocked.set()
                await asyncio.Event().wait()  # parked until the test cancels it
                return
            await super().finish(outcome)

    sink = BlockingSink()

    async def run(_b, _s, _sig) -> str:
        return "done"

    driver = asyncio.create_task(_drive(sink, run))
    await asyncio.wait_for(blocked.wait(), WAIT)
    driver.cancel()
    with pytest.raises(asyncio.CancelledError):
        await driver
    assert sink.finished == ["done", "drain"]
    assert sink.closed == 1
