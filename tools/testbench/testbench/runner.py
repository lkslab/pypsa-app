"""Batch runner: queues batches, runs one subprocess at a time, records its end.

The start of a batch is the `Starter` port; tests replace it with a fake so no
subprocess runs. The queue is in-memory, the `batches` state column is what a
restart recovers from.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

import httpx

from testbench.client import AppError
from testbench.scheduler import (
    batch_id,
    build_argv,
    is_due,
    target_of,
    unchanged,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from testbench.batches import BatchRow, BatchState, BatchStore
    from testbench.client import AppClient
    from testbench.config import BenchConfig
    from testbench.triggers import Trigger, TriggerStore

logger = logging.getLogger(__name__)

_TAIL_LINES = 40
_CHUNK_BYTES = 65536
_TICK_SECONDS = 60.0
_FLUSH_SECONDS = 5.0
_UNCHANGED = "nothing changed"


class BatchProcess(Protocol):
    async def wait(self) -> int: ...

    def terminate(self) -> None: ...

    def stderr_tail(self) -> str: ...


class Starter(Protocol):
    async def start(self, argv: list[str]) -> BatchProcess: ...


async def drain_lines(
    stream: asyncio.StreamReader, lines: collections.deque[str]
) -> None:
    """Feed `lines` from `stream` in chunks, so no line length can stall the pipe."""
    pending = b""
    while chunk := await stream.read(_CHUNK_BYTES):
        *complete, pending = (pending + chunk).split(b"\n")
        for line in complete:
            lines.append(line.decode(errors="replace"))
    if pending:
        lines.append(pending.decode(errors="replace"))


class _Subprocess:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc
        self._lines: collections.deque[str] = collections.deque(maxlen=_TAIL_LINES)
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        await drain_lines(stream, self._lines)

    async def wait(self) -> int:
        code = await self._proc.wait()
        await self._reader
        return code

    def terminate(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()

    def stderr_tail(self) -> str:
        return "\n".join(self._lines)


class SubprocessStarter:
    async def start(self, argv: list[str]) -> BatchProcess:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        return _Subprocess(proc)


class BatchRunner:
    def __init__(  # noqa: PLR0913
        self,
        batches: BatchStore,
        triggers: TriggerStore,
        client: AppClient,
        config: BenchConfig,
        starter: Starter,
        *,
        tick_seconds: float = _TICK_SECONDS,
        flush_seconds: float = _FLUSH_SECONDS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._batches = batches
        self._triggers = triggers
        self._client = client
        self._config = config
        self._starter = starter
        self._tick_seconds = tick_seconds
        self._flush_seconds = flush_seconds
        self._clock = clock
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._current: str | None = None
        self._process: BatchProcess | None = None
        self._cancel_requested = False

    def _record(
        self,
        row: BatchRow,
        state: BatchState,
        *,
        reason: str | None = None,
        exit_code: int | None = None,
        stderr_tail: str | None = None,
    ) -> None:
        self._batches.set_state(
            row.batch,
            state,
            reason=reason,
            exit_code=exit_code,
            stderr_tail=stderr_tail,
        )
        if row.trigger_id is not None:
            self._triggers.set_last(row.trigger_id, row.batch, state)

    def _fresh_id(self, trigger: Trigger, now: datetime) -> str:
        base = batch_id(trigger, now)
        candidate, n = base, 1
        while self._batches.batch_row(candidate) is not None:
            n += 1
            candidate = f"{base}-{n}"
        return candidate

    async def _is_unchanged(self, trigger: Trigger) -> bool:
        try:
            version = await self._client.version()
        except (AppError, httpx.HTTPError):
            return False
        last = self._batches.last_finished_manifest(trigger.id)
        return unchanged(target_of(version, self._config), last)

    async def enqueue(
        self, trigger: Trigger, *, now: datetime, force: bool
    ) -> BatchRow:
        batch = self._fresh_id(trigger, now)
        if not force and await self._is_unchanged(trigger):
            self._batches.record_skipped(batch, trigger.id, _UNCHANGED, now)
            self._triggers.set_last(trigger.id, batch, "skipped")
        else:
            self._batches.enqueue(batch, trigger.id, trigger.aa, now)
            self._triggers.set_last(trigger.id, batch, "queued")
            self._queue.put_nowait(batch)
        row = self._batches.batch_row(batch)
        if row is None:
            msg = "enqueued batch vanished"
            raise RuntimeError(msg)
        return row

    async def cancel(self, batch: str) -> bool:
        row = self._batches.batch_row(batch)
        if row is None:
            return False
        if row.state == "queued":
            self._record(row, "cancelled")
            return True
        if row.state == "running" and batch == self._current:
            self._cancel_requested = True
            if self._process is not None:
                self._process.terminate()
            return True
        return False

    async def tick(self, now: datetime) -> None:
        for trigger in self._triggers.list():
            last = self._batches.last_queued_at(trigger.id)
            if is_due(trigger, last, now):
                await self.enqueue(trigger, now=now, force=False)

    def recover(self) -> None:
        recovery = self._batches.recover()
        for batch, trigger_id in recovery.failed:
            if trigger_id is not None:
                self._triggers.set_last(trigger_id, batch, "failed")
        for batch in recovery.queued:
            self._queue.put_nowait(batch)

    async def tick_forever(self) -> None:
        while True:
            try:
                await self.tick(self._clock())
            except Exception:
                logger.exception("scheduler tick failed")
            await asyncio.sleep(self._tick_seconds)

    async def work_forever(self) -> None:
        while True:
            batch = await self._queue.get()
            try:
                await self._run(batch)
            except Exception:
                logger.exception("batch %s crashed the runner", batch)
            finally:
                self._current = None
                self._process = None

    async def _run(self, batch: str) -> None:
        row = self._batches.batch_row(batch)
        if row is None or row.state != "queued":
            return
        trigger = None if row.trigger_id is None else self._triggers.get(row.trigger_id)
        if trigger is None:
            self._record(row, "failed", reason="trigger deleted")
            return
        self._current = batch
        self._cancel_requested = False
        self._record(row, "running")
        try:
            argv = build_argv(trigger, batch, self._config, self._triggers.settings())
            process = await self._starter.start(argv)
        except Exception as exc:
            logger.exception("batch %s could not start", batch)
            self._record(row, "failed", reason=f"could not start: {exc}")
            return
        self._process = process
        if self._cancel_requested:
            process.terminate()
        code = await self._wait(row, process)
        tail = process.stderr_tail()
        current = self._batches.batch_row(batch)
        if self._cancel_requested:
            state: BatchState = "cancelled"
        elif current is not None and current.finished_at is not None:
            state = "finished"
        else:
            state = "failed"
        self._record(row, state, exit_code=code, stderr_tail=tail)

    async def _wait(self, row: BatchRow, process: BatchProcess) -> int:
        waiting = asyncio.ensure_future(process.wait())
        try:
            while True:
                done, _ = await asyncio.wait({waiting}, timeout=self._flush_seconds)
                if done:
                    return waiting.result()
                self._batches.set_stderr_tail(row.batch, process.stderr_tail())
        finally:
            if not waiting.done():
                waiting.cancel()

    def shutdown(self) -> None:
        """Terminate the running process, if any."""
        if self._process is not None:
            self._process.terminate()
