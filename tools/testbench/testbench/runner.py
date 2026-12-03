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

from testbench import pr_target
from testbench.client import AppError
from testbench.pr_target import PrTargetError
from testbench.scheduler import (
    batch_id,
    build_argv,
    build_pr_argv,
    is_due,
    pr_env,
    target_of,
    unchanged,
    untrusted_env,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from testbench.batches import BatchRow, BatchState, BatchStore
    from testbench.client import AppClient
    from testbench.config import BenchConfig
    from testbench.triggers import Settings, Trigger, TriggerStore

logger = logging.getLogger(__name__)

_TAIL_LINES = 40
_CHUNK_BYTES = 65536
_TICK_SECONDS = 60.0
_FLUSH_SECONDS = 5.0
_UNCHANGED = "nothing changed"
_BUILD_STEPS = (["npm", "ci"], ["npx", "vite", "build"])


def _pr_ref(batch: str) -> str:
    return f"refs/testbench/{batch}"


class BatchProcess(Protocol):
    async def wait(self) -> int: ...

    def terminate(self) -> None: ...

    def stderr_tail(self) -> str: ...


class Starter(Protocol):
    async def start(
        self,
        argv: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> BatchProcess: ...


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
        stream = self._proc.stdout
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
    async def start(
        self,
        argv: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> BatchProcess:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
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

    def _settings(self) -> Settings:
        return self._triggers.settings(self._config.priced_models())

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
        if trigger.kind == "pr":
            await self._enqueue_pr(trigger, batch, now)
        elif not force and await self._is_unchanged(trigger):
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

    async def _enqueue_pr(self, trigger: Trigger, batch: str, now: datetime) -> None:
        """Fetch the head as of the press; a git failure is a failed batch."""
        number = trigger.pr_number
        if number is None:
            msg = "pr trigger without a pr number"
            raise RuntimeError(msg)
        try:
            sha = await asyncio.to_thread(
                pr_target.fetch_head, self._config, number, _pr_ref(batch)
            )
        except PrTargetError as exc:
            self._batches.enqueue(batch, trigger.id, trigger.aa, now, pr_number=number)
            self._record(
                self._queued_row(batch),
                "failed",
                reason=f"fetch failed: {exc.message}",
                stderr_tail=exc.stderr,
            )
            return
        self._batches.enqueue(
            batch, trigger.id, trigger.aa, now, pr_number=number, pr_sha=sha
        )
        self._triggers.set_last(trigger.id, batch, "queued")
        self._queue.put_nowait(batch)

    def _queued_row(self, batch: str) -> BatchRow:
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
        if trigger.kind == "pr":
            await self._run_pr(row, trigger)
            return
        try:
            argv = build_argv(trigger, batch, self._config, self._settings())
        except Exception as exc:
            logger.exception("batch %s could not start", batch)
            self._record(row, "failed", reason=f"could not start: {exc}")
            return
        result = await self._execute(row, argv)
        if result is not None:
            await self._finish(row, *result)

    async def _execute(
        self,
        row: BatchRow,
        argv: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str] | None:
        """Run one step to its end; None when it could not start (recorded)."""
        try:
            process = await self._starter.start(argv, cwd=cwd, env=env)
        except Exception as exc:
            logger.exception("batch %s could not start", row.batch)
            self._record(row, "failed", reason=f"could not start: {exc}")
            return None
        self._process = process
        if self._cancel_requested:
            process.terminate()
        code = await self._wait(row, process)
        return code, process.stderr_tail()

    async def _finish(self, row: BatchRow, code: int, tail: str) -> None:
        current = self._batches.batch_row(row.batch)
        if self._cancel_requested:
            state: BatchState = "cancelled"
        elif current is not None and current.finished_at is not None:
            state = "finished"
        else:
            state = "failed"
        self._record(row, state, exit_code=code, stderr_tail=tail)

    async def _run_pr(self, row: BatchRow, trigger: Trigger) -> None:
        worktree: Path | None = None
        try:
            if row.pr_number is None or row.pr_sha is None:
                self._record(row, "failed", reason="pr target missing")
                return
            try:
                worktree = await asyncio.to_thread(
                    pr_target.add_worktree, self._config, row.pr_number, row.pr_sha
                )
            except PrTargetError as exc:
                self._record(
                    row,
                    "failed",
                    reason=f"worktree failed: {exc.message}",
                    stderr_tail=exc.stderr,
                )
                return
            app_dir = worktree / "frontend" / "app"
            for step in _BUILD_STEPS:
                result = await self._execute(
                    row, step, cwd=app_dir, env=untrusted_env()
                )
                if result is None:
                    return
                code, tail = result
                if self._cancel_requested:
                    await self._finish(row, code, tail)
                    return
                if code != 0:
                    self._record(
                        row,
                        "failed",
                        reason=f"build failed: {' '.join(step)} exited {code}",
                        exit_code=code,
                        stderr_tail=tail,
                    )
                    return
            argv = build_pr_argv(
                trigger,
                row.batch,
                self._config,
                self._settings(),
                row.pr_sha,
            )
            result = await self._execute(row, argv, env=pr_env(self._config, worktree))
            if result is not None:
                await self._finish(row, *result)
        finally:
            await asyncio.shield(
                asyncio.to_thread(self._cleanup_pr, worktree, row.batch)
            )

    def _cleanup_pr(self, worktree: Path | None, batch: str) -> None:
        target = worktree or self._config.data_dir / "pr" / "worktrees" / batch
        try:
            pr_target.remove(self._config, target, _pr_ref(batch))
        except PrTargetError:
            logger.exception("could not remove the worktree of batch %s", batch)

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
