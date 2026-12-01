"""BatchRunner with a recording Starter: no subprocess, no timing."""

from __future__ import annotations

import asyncio
import collections
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from testbench.batches import BatchStore
from testbench.client import AppError
from testbench.config import BenchConfig
from testbench.evals.report import BatchManifest
from testbench.runner import BatchRunner, drain_lines
from testbench.triggers import TriggerIn, TriggerStore
from tests.helpers.batch_fakes import FakeProcess, FakeStarter, VersionClient, settle

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from testbench.triggers import Trigger

NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


class Rig:
    def __init__(self) -> None:
        self.config = BenchConfig(app_url="http://dev:8000", sim_model="sim-1")
        self.batches = BatchStore(Path(":memory:"))
        self.triggers = TriggerStore(Path(":memory:"))
        self.starter = FakeStarter()
        self.client = VersionClient({"version": "1.0+gabc", "agent_models": ["m"]})
        self.runner = BatchRunner(
            self.batches,
            self.triggers,
            self.client,  # type: ignore[arg-type]
            self.config,
            self.starter,
            flush_seconds=0.001,
        )
        self.trigger: Trigger = self.triggers.create(
            TriggerIn(name="t", schedule="0 2 * * *", tier="regression", enabled=True)
        )

    def state(self, batch: str) -> str:
        row = self.batches.batch_row(batch)
        assert row is not None
        return row.state

    def adopt(self, batch: str) -> None:
        conn = self.batches._conn
        with conn:
            conn.execute(
                "UPDATE batches SET trigger_id = ? WHERE batch = ?",
                (self.trigger.id, batch),
            )

    def stamp_finished(self, batch: str) -> None:
        manifest = BatchManifest(
            batch=batch,
            started_at=NOW,
            app_commit="abc",
            assistant_model="m",
            sim_model="sim-1",
            judge_model="sim-1",
        )
        self.batches.start_batch(manifest)
        self.batches.set_state(batch, "running")
        self.batches.finish_batch(batch, NOW)


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    r = Rig()
    worker = asyncio.create_task(r.runner.work_forever())
    yield r
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    r.batches.close()
    r.triggers.close()


async def test_run_moves_through_running_to_finished(rig: Rig) -> None:
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    assert row.state == "queued"
    await settle(lambda: rig.starter.processes)
    assert rig.state(row.batch) == "running"
    assert "--batch" in rig.starter.processes[0].argv
    rig.stamp_finished(row.batch)
    rig.starter.processes[0].exit(1, "gate failed")
    await settle(lambda: rig.triggers.get(rig.trigger.id).last_state == "finished")  # type: ignore[union-attr]
    done = rig.batches.batch_row(row.batch)
    assert done is not None
    assert done.state == "finished"
    assert (done.exit_code, done.stderr_tail) == (1, "gate failed")
    assert rig.triggers.get(rig.trigger.id).last_state == "finished"  # type: ignore[union-attr]


async def test_exit_without_finished_at_fails_with_tail(rig: Rig) -> None:
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    await settle(lambda: rig.starter.processes)
    rig.starter.processes[0].exit(2, "boom")
    await settle(lambda: rig.state(row.batch) == "failed")
    done = rig.batches.batch_row(row.batch)
    assert done is not None
    assert (done.exit_code, done.stderr_tail) == (2, "boom")


async def test_stderr_tail_is_flushed_while_running(rig: Rig) -> None:
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    await settle(lambda: rig.starter.processes)
    rig.starter.processes[0].tail = "progress"

    def flushed() -> bool:
        current = rig.batches.batch_row(row.batch)
        return current is not None and current.stderr_tail == "progress"

    for _ in range(200):
        if flushed():
            break
        await asyncio.sleep(0.005)
    assert flushed()


async def test_batches_run_one_after_the_other(rig: Rig) -> None:
    first = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    second = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    assert first.batch != second.batch
    await settle(lambda: rig.starter.processes)
    await asyncio.sleep(0)
    assert len(rig.starter.processes) == 1
    assert rig.state(second.batch) == "queued"
    rig.starter.processes[0].exit(0)
    await settle(lambda: len(rig.starter.processes) == 2)
    assert rig.state(second.batch) == "running"


async def test_cancel_queued_batch_never_starts(rig: Rig) -> None:
    await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    second = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    await settle(lambda: rig.starter.processes)
    assert await rig.runner.cancel(second.batch)
    assert rig.state(second.batch) == "cancelled"
    rig.starter.processes[0].exit(0)
    await settle(lambda: rig.state(rig.batches.batch_rows()[-1].batch) != "running")
    await asyncio.sleep(0)
    assert len(rig.starter.processes) == 1
    assert not await rig.runner.cancel(second.batch)


async def test_cancel_running_batch_terminates(rig: Rig) -> None:
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    await settle(lambda: rig.starter.processes)
    assert await rig.runner.cancel(row.batch)
    assert rig.starter.processes[0].terminated
    await settle(lambda: rig.state(row.batch) == "cancelled")
    assert rig.triggers.get(rig.trigger.id).last_state == "cancelled"  # type: ignore[union-attr]


async def test_tick_skips_unchanged_target(rig: Rig) -> None:
    rig.stamp_finished("old")
    rig.batches.set_state("old", "finished")
    rig.adopt("old")
    later = datetime(2030, 1, 1, tzinfo=UTC)
    await rig.runner.tick(later)
    rows = [r for r in rig.batches.batch_rows(rig.trigger.id) if r.batch != "old"]
    assert [(r.state, r.reason) for r in rows] == [("skipped", "nothing changed")]
    assert not rig.starter.processes
    assert rig.triggers.get(rig.trigger.id).last_state == "skipped"  # type: ignore[union-attr]


async def test_run_now_skips_the_unchanged_check(rig: Rig) -> None:
    rig.stamp_finished("old")
    rig.adopt("old")
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    assert row.state == "queued"
    await settle(lambda: rig.starter.processes)


@pytest.mark.parametrize(
    "error", [AppError(500, "down"), httpx.ConnectError("refused")]
)
async def test_version_error_never_skips(rig: Rig, error: Exception) -> None:
    rig.stamp_finished("old")
    rig.adopt("old")
    rig.client.value = error
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=False)
    assert row.state == "queued"


async def test_recover_requeues_queued_rows() -> None:
    r = Rig()
    r.batches.enqueue("b1", r.trigger.id, False, NOW)  # noqa: FBT003
    r.batches.enqueue("b2", r.trigger.id, False, NOW.replace(minute=5))  # noqa: FBT003
    r.runner.recover()
    worker = asyncio.create_task(r.runner.work_forever())
    await settle(lambda: r.starter.processes)
    assert "b1" in r.starter.processes[0].argv
    r.starter.processes[0].exit(0)
    await settle(lambda: len(r.starter.processes) == 2)
    assert "b2" in r.starter.processes[1].argv
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


async def test_recover_marks_failed_rows_on_their_trigger() -> None:
    r = Rig()
    r.batches.enqueue("old", r.trigger.id, False, NOW)  # noqa: FBT003
    r.batches.set_state("old", "running")
    r.triggers.set_last(r.trigger.id, "old", "running")
    r.runner.recover()
    last = r.triggers.get(r.trigger.id)
    assert last is not None
    assert (last.last_batch, last.last_state) == ("old", "failed")


async def test_stderr_flush_keeps_a_finished_state(rig: Rig) -> None:
    row = await rig.runner.enqueue(rig.trigger, now=NOW, force=True)
    await settle(lambda: rig.starter.processes)
    rig.stamp_finished(row.batch)
    rig.starter.processes[0].tail = "late"

    def flushed() -> bool:
        current = rig.batches.batch_row(row.batch)
        return current is not None and current.stderr_tail == "late"

    for _ in range(200):
        if flushed():
            break
        await asyncio.sleep(0.005)
    assert flushed()
    assert rig.state(row.batch) == "finished"


class _RaisingStarter:
    async def start(self, argv: list[str]) -> FakeProcess:
        msg = "embedded null byte"
        raise ValueError(msg)


async def test_any_start_error_fails_the_batch() -> None:
    r = Rig()
    r.runner._starter = _RaisingStarter()
    row = await r.runner.enqueue(r.trigger, now=NOW, force=True)
    worker = asyncio.create_task(r.runner.work_forever())
    await settle(lambda: r.state(row.batch) == "failed")
    current = r.triggers.get(r.trigger.id)
    assert current is not None
    assert current.last_state == "failed"
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


async def test_tail_survives_a_line_over_the_stream_limit() -> None:
    stream = asyncio.StreamReader()
    stream.feed_data(b"first\n" + b"x" * 200_000 + b"\nlast\n")
    stream.feed_eof()
    lines = collections.deque[str](maxlen=3)
    await drain_lines(stream, lines)
    assert lines[0] == "first"
    assert len(lines[1]) == 200_000
    assert lines[2] == "last"
