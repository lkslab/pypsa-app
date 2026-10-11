"""Detached jobs: a turn or a cell run executes on the agent, not on the
request that began it.

`Jobs.start` launches one job per key and returns at once. A turn job runs
`turn_events`, pushes every event through a `Pusher`, and settles the turn with
a final batch. Nothing about the starting connection stops a job: only the
api's cancel ack, the job's timeout, a refusal from the api, a replacing job
under the same key, or a drain does.
"""

import asyncio
import contextlib
import logging
from collections.abc import Coroutine
from typing import Any, Literal

from agent.loop import turn_events
from agent.push import Outcome, Pusher, PushSink
from agent.title import title_turn
from agent_contract.schemas import TurnRequest
from runner.percall.executor import Executor

logger = logging.getLogger(__name__)

# Bounds the titling that delays the final push.
TITLE_TIMEOUT = 15.0
# Seconds past the turn timeout the final push may still retry. The turn token
# lives timeout + 60 from its minting, which precedes the job start by up to the
# hand-over's 10s request timeout, so 45 keeps the deadline inside it.
DEADLINE_SLACK = 45.0


class _Run:
    """What the child task learned while forwarding the run's events."""

    def __init__(self) -> None:
        self.outcome: Outcome = "complete"
        self.text: list[str] = []


async def _forward(
    request: TurnRequest, executor: Executor | None, pusher: Pusher, run: _Run
) -> None:
    """Forward the run's events to the pusher, under the turn timeout."""
    try:
        async with asyncio.timeout(request.timeout):
            async with contextlib.aclosing(
                turn_events(request, executor=executor)
            ) as events:
                async for event, data in events:
                    if event == "done":
                        continue
                    if event == "error":
                        run.outcome = "error"
                    elif event == "text-delta" and "agent" not in data:
                        run.text.append(str(data.get("delta", "")))
                    pusher.put(event, data)
    except TimeoutError:
        run.outcome = "error"
        pusher.put("error", {"kind": "timeout", "message": "Turn timed out"})


async def _title(request: TurnRequest, run: _Run, pusher: Pusher) -> None:
    """Queue the `title` event for a completed turn, bounded by `TITLE_TIMEOUT`."""
    text = "".join(run.text).strip()
    if request.title is None or not text:
        return
    proposals = None
    try:
        proposals = await asyncio.wait_for(
            title_turn(
                request.title, request.roles, text, session_id=request.session_id
            ),
            TITLE_TIMEOUT,
        )
    except TimeoutError:
        logger.warning("Title timed out", extra={"session_id": request.session_id})
    if proposals is not None:
        pusher.put("title", proposals)


Wait = Literal["gone", "cancelled", "finished"]


async def wait_for_child(child: asyncio.Task[None], pusher: Pusher) -> Wait:
    """Wait for `child` to end or the pusher to stop it.

    "gone": the api refused the job for good, the child is cancelled and the
    job should end at once. "cancelled": a cancel ack arrived while the child
    ran, the child is cancelled and awaited. "finished": the child ended on
    its own, the caller awaits it for its result. Cancelling the caller
    cancels the child too.
    """
    stoppers = [
        asyncio.create_task(pusher.cancelled.wait()),
        asyncio.create_task(pusher.gone.wait()),
    ]
    try:
        await asyncio.wait({child, *stoppers}, return_when=asyncio.FIRST_COMPLETED)
        if pusher.gone.is_set():
            return "gone"
        if pusher.cancelled.is_set() and not child.done():
            child.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await child
            return "cancelled"
        return "finished"
    finally:
        for task in (child, *stoppers):
            task.cancel()
        await asyncio.gather(child, *stoppers, return_exceptions=True)


async def close_job(pusher: Pusher, sink: PushSink) -> None:
    """Stop the flush loop and close the sink, whatever the job's ending."""
    try:
        await pusher.aclose()
    finally:
        aclose = getattr(sink, "aclose", None)
        if aclose is not None:
            await aclose()


async def run_turn_job(
    request: TurnRequest, executor: Executor | None, sink: PushSink
) -> None:
    """Run one turn and push its events, settling it with a final batch."""
    loop = asyncio.get_running_loop()
    pusher = Pusher(sink, deadline=loop.time() + request.timeout + DEADLINE_SLACK)
    run = _Run()
    pusher.start()
    child = asyncio.create_task(_forward(request, executor, pusher, run))
    try:
        waited = await wait_for_child(child, pusher)
        if waited == "gone":
            return
        if waited == "cancelled":
            run.outcome = "cancelled"
            pusher.put("error", {"kind": "cancelled", "message": "Turn cancelled"})
        else:
            try:
                await child
            except Exception:
                logger.exception(
                    "Turn job failed", extra={"message_id": request.message_id}
                )
                run.outcome = "error"
                pusher.put("error", {"kind": "provider", "message": "Turn failed"})
        if run.outcome == "complete":
            await _title(request, run, pusher)
        if not await pusher.finish(run.outcome) and not pusher.gone.is_set():
            logger.warning(
                "Final push was never acked",
                extra={"message_id": request.message_id},
            )
    finally:
        await close_job(pusher, sink)


class Jobs:
    """The detached jobs running on this agent, one per key."""

    def __init__(self) -> None:
        self._jobs: dict[str, asyncio.Task[None]] = {}
        self.draining = False

    def __contains__(self, key: object) -> bool:
        return key in self._jobs

    def start(self, key: str, job: Coroutine[Any, Any, None]) -> bool:
        """Launch `job`, False (and `job` discarded) when `key` is already running."""
        if key in self._jobs:
            job.close()
            return False
        self._launch(key, job)
        return True

    def replace(self, key: str, job: Coroutine[Any, Any, None]) -> None:
        """Cancel the job under `key` without awaiting it, then launch `job`.

        Whatever lock the old job holds queues the new one behind its teardown.
        """
        old = self._jobs.get(key)
        if old is not None:
            old.cancel()
        self._launch(key, job)

    def _launch(self, key: str, job: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(job)
        self._jobs[key] = task

        def _forget(done: asyncio.Task[None]) -> None:
            if self._jobs.get(key) is done:
                del self._jobs[key]

        task.add_done_callback(_forget)

    async def drain(self, grace: float) -> None:
        """Stop accepting jobs, wait up to `grace` seconds for the running
        ones, then cancel the rest with no terminal push. The api's reaper
        marks those interrupted."""
        self.draining = True
        tasks = list(self._jobs.values())
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=grace)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


__all__ = [
    "DEADLINE_SLACK",
    "TITLE_TIMEOUT",
    "Jobs",
    "close_job",
    "run_turn_job",
    "wait_for_child",
]
