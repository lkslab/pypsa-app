"""The in-loop job contract and `drive`, which runs and settles one job."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal, Protocol

logger = logging.getLogger(__name__)


class JobRef(Protocol):
    """The part of a claimed worker job a runner reads, without importing the model."""

    @property
    def ref_id(self) -> uuid.UUID: ...


@dataclass
class JobSignals:
    """What the worker tells an in-loop runner, ``cancel`` or ``stop``."""

    cancel: asyncio.Event
    stop: asyncio.Event


InLoopRunner = Callable[[JobRef, JobSignals], Coroutine[Any, Any, None]]

Waited = Literal["gone", "cancelled", "finished"]


async def wait_for(
    task: asyncio.Task[Any], signals: JobSignals, gone: asyncio.Event
) -> Waited:
    """Wait for `task` to end, or for the row to go or a cancel."""
    watchers = [asyncio.create_task(event.wait()) for event in (gone, signals.cancel)]
    try:
        await asyncio.wait({task, *watchers}, return_when=asyncio.FIRST_COMPLETED)
        if gone.is_set():
            return "gone"
        return "finished" if task.done() else "cancelled"
    finally:
        for pending in (task, *watchers):
            pending.cancel()
        # gather still raises if this task is cancelled meanwhile.
        await asyncio.gather(task, *watchers, return_exceptions=True)


class JobSink(Protocol):
    """Where a job's outcome settles."""

    gone: asyncio.Event

    async def finish(self, outcome: Any) -> object: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class Outcomes[O]:
    """The outcomes `drive` settles itself, when the run gives none."""

    # The run raised.
    error: O
    # Cancelled past the drain grace.
    drain: O
    # A callable, as the turn's answer may be complete already.
    cancel: Callable[[], O]


async def drive[B, S: JobSink, O](
    job: JobRef,
    signals: JobSignals,
    *,
    kind: str,
    begin: Callable[[uuid.UUID], Awaitable[B | None]],
    sink: Callable[[B], S],
    run: Callable[[B, S, JobSignals], Coroutine[Any, Any, O]],
    outcomes: Outcomes[O],
) -> None:
    """Begin the job, run it, and settle one outcome on its sink."""
    begun = await begin(job.ref_id)
    if begun is None:
        return
    s = sink(begun)
    try:
        task = asyncio.create_task(run(begun, s, signals))
        try:
            waited = await wait_for(task, signals, s.gone)
            if waited == "gone":
                return
            if waited == "cancelled":
                await s.finish(outcomes.cancel())
                return
            if task.cancelled() or task.exception() is not None:
                logger.error(
                    "%s job failed",
                    kind,
                    extra={"ref_id": str(job.ref_id)},
                    exc_info=None if task.cancelled() else task.exception(),
                )
                await s.finish(outcomes.error)
                return
            await s.finish(task.result())
        except asyncio.CancelledError:
            await asyncio.shield(s.finish(outcomes.drain))
            raise
    finally:
        await s.aclose()
