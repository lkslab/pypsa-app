"""Detached jobs: a turn or cell run executes on the agent, not on its request."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Coroutine
from typing import Any, Literal

from pydantic_ai.messages import ModelMessagesTypeAdapter

from agent_contract.schemas import ProjectDirInfo, SummaryEntry, TurnRequest
from pypsa_app.backend.agent.compaction import (
    COMPACT_AT_TOKENS,
    context_tokens,
    summarize,
)
from pypsa_app.backend.agent.loop import to_history, turn_deps, turn_events
from pypsa_app.backend.agent.push import Outcome, Pusher, PushSink
from pypsa_app.backend.agent.title import title_turn
from pypsa_app.backend.schemas.turn import MonitorContext
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import Executor, LocalExecutor

logger = logging.getLogger(__name__)

# Bounds the titling that delays the final push.
TITLE_TIMEOUT = 15.0
# Bounds the summarising that delays the final push.
COMPACTION_TIMEOUT = 60.0
# Seconds kept between the end of compaction and the pusher's deadline.
COMPACTION_MARGIN = 10.0
# Seconds past the turn timeout the final push may still retry. The turn token
# lives timeout + 60 from its minting, which precedes the job start by up to the
# hand-over's 10s request timeout, so 45 keeps the deadline inside it.
DEADLINE_SLACK = 45.0


class _Run:
    """What the child task learned while forwarding the run's events."""

    def __init__(self) -> None:
        self.outcome: Outcome = "complete"
        self.text: list[str] = []
        # The turn's new messages, from its `history` event.
        self.messages: list[dict[str, Any]] | None = None


def turn_input_from_request(request: TurnRequest) -> TurnInput:
    """The `TurnInput` the wire `TurnRequest` carries, for the HTTP hand-over.

    Transitional glue, deleted once the worker runs turns.
    """
    project = request.project
    return TurnInput(
        session_id=uuid.UUID(request.session_id),
        message_id=uuid.UUID(request.message_id),
        user_id=uuid.UUID(request.user_id),
        project_id=uuid.UUID(project.project_id) if project else uuid.UUID(int=0),
        prompt=request.prompt,
        history=request.history,
        instructions=request.instructions,
        skills=tuple(request.skills),
        invoked_skills=tuple(request.invoked_skills),
        monitors=request.monitors or MonitorContext(),
        roles=request.roles,
        exec=request.exec,
        project=project or ProjectDirInfo(project_id="", workdir=""),
        knowledge=request.knowledge,
        backends=request.backends,
        local_mode=request.local_mode,
        timeout=request.timeout,
        title=request.title,
    )


async def _forward(
    request: TurnRequest, executor: Executor | None, pusher: Pusher, run: _Run
) -> None:
    """Forward the run's events to the pusher, under the turn timeout."""
    turn = turn_input_from_request(request)
    deps = turn_deps(
        turn, executor=executor or LocalExecutor(), registry=BackendRegistry()
    )
    if request.project is None:
        deps.project = None
    if request.monitors is None:
        deps.monitors = None
    try:
        async with asyncio.timeout(request.timeout):
            async with contextlib.aclosing(turn_events(turn, deps)) as events:
                async for event, data in events:
                    if event == "done":
                        continue
                    if event == "error":
                        run.outcome = "error"
                    elif event == "history":
                        run.messages = data["messages"]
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


async def _compact(
    request: TurnRequest, run: _Run, pusher: Pusher, budget: float
) -> None:
    """Queue the `compaction` event when the turn ended over `COMPACT_AT_TOKENS`.

    Summarises only the history the turn received, so the turn itself stays the
    raw tail. A timeout within `budget` seconds pushes nothing and the next turn
    retries.
    """
    if run.messages is None or all(
        isinstance(entry, SummaryEntry) for entry in request.history
    ):
        return
    try:
        history = to_history(request.history)
        new = ModelMessagesTypeAdapter.validate_python(run.messages)
        over = context_tokens(history + new) >= COMPACT_AT_TOKENS
    except Exception:
        logger.warning(
            "Compaction skipped, history unreadable",
            exc_info=True,
            extra={"session_id": request.session_id},
        )
        return
    if not over:
        return
    try:
        text = await asyncio.wait_for(
            summarize(request.roles, history, session_id=request.session_id), budget
        )
    except TimeoutError:
        logger.warning(
            "Compaction timed out",
            exc_info=True,
            extra={"session_id": request.session_id},
        )
        return
    if text is not None:
        pusher.put("compaction", {"summary": text})


Wait = Literal["gone", "cancelled", "finished"]


async def wait_for_child(child: asyncio.Task[None], pusher: Pusher) -> Wait:
    """Wait for `child` to end, or for the pusher to report it gone or cancelled."""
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
            # gather, not a bare await: it still raises when this task itself
            # is cancelled meanwhile, where suppressing would swallow that.
            await asyncio.gather(child, return_exceptions=True)
            return "cancelled"
    except asyncio.CancelledError:
        # The job itself was cancelled (replaced or drained): stop pushing
        # before the child's teardown, which must not speak for the old run.
        await pusher.aclose()
        raise
    else:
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
        if run.outcome == "complete" and not (
            pusher.gone.is_set() or pusher.cancelled.is_set()
        ):
            budget = min(
                COMPACTION_TIMEOUT,
                pusher.deadline - loop.time() - COMPACTION_MARGIN,
            )
            await asyncio.gather(
                _title(request, run, pusher),
                _compact(request, run, pusher, budget),
            )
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
        self._orders: dict[str, float] = {}
        # Cancelled jobs still tearing down, so drain can wait for them.
        self._retiring: set[asyncio.Task[None]] = set()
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

    def replace(
        self, key: str, job: Coroutine[Any, Any, None], *, order: float
    ) -> bool:
        """Cancel the job under `key` without awaiting it, then launch `job`.

        A live job with a newer `order` stays, and `job` is discarded (False):
        the incoming one was superseded while its hand-over was in flight.
        """
        old = self._jobs.get(key)
        if old is not None:
            if self._orders.get(key, order) > order:
                job.close()
                return False
            old.cancel()
            self._retiring.add(old)
            old.add_done_callback(self._retiring.discard)
        self._launch(key, job, order)
        return True

    def _launch(
        self, key: str, job: Coroutine[Any, Any, None], order: float | None = None
    ) -> None:
        task = asyncio.create_task(job)
        self._jobs[key] = task
        if order is None:
            self._orders.pop(key, None)
        else:
            self._orders[key] = order

        def _forget(done: asyncio.Task[None]) -> None:
            if self._jobs.get(key) is done:
                del self._jobs[key]
                self._orders.pop(key, None)

        task.add_done_callback(_forget)

    async def drain(self, grace: float) -> None:
        """Stop accepting jobs, wait up to `grace` seconds, then cancel the rest."""
        self.draining = True
        tasks = [*self._jobs.values(), *self._retiring]
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=grace)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


__all__ = [
    "COMPACTION_TIMEOUT",
    "DEADLINE_SLACK",
    "TITLE_TIMEOUT",
    "Jobs",
    "close_job",
    "run_turn_job",
    "wait_for_child",
]
