"""The worker's `turn` runner: claim the message row, run the turn, persist it.

`run_turn` is an in-loop runner (`agent.deps.InLoopRunner`). It claims the row
through `begin_turn`, runs `turn_events` as a forward task into a `TurnSink`
under the turn timeout, and ends the turn on one of three outcomes: the run's own
(`complete` or `error`), `cancelled` when the job's cancel flag is seen, and no
write at all once the row is gone. The worker's stop lets the turn finish within
the grace; a task cancelled past it settles `interrupted` with its parts kept.
Title and compaction run only after a `complete` turn.
"""

import asyncio
import contextlib
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic_ai.messages import ModelMessagesTypeAdapter

from pypsa_app.backend.agent.compaction import (
    COMPACT_AT_TOKENS,
    context_tokens,
    summarize,
)
from pypsa_app.backend.agent.deps import JobRef, JobSignals, wait_for
from pypsa_app.backend.agent.loop import to_history, turn_deps, turn_events
from pypsa_app.backend.agent.title import title_turn
from pypsa_app.backend.schemas.turn import SummaryEntry
from pypsa_app.backend.services.agent.turn_begin import TurnRefused, begin_turn
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_log import TurnLog
from pypsa_app.backend.services.agent.turn_sink import TurnSink, fail_turn
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.runtime import ExecRuntime

if TYPE_CHECKING:
    from agent_contract.events import Outcome

logger = logging.getLogger(__name__)

# Bounds the titling that delays the turn's end.
TITLE_TIMEOUT = 15.0
# Bounds the summarising that delays the turn's end.
COMPACTION_TIMEOUT = 60.0


class _Run:
    """What the forward task learned while running the turn."""

    def __init__(self) -> None:
        self.outcome: Outcome = "complete"
        self.text: list[str] = []
        # The turn's new messages, from its `history` event.
        self.messages: list[dict[str, Any]] | None = None


async def _forward(
    turn: TurnInput,
    runtime: ExecRuntime,
    registry: BackendRegistry,
    sink: TurnSink,
    run: _Run,
) -> None:
    """Put the run's events on the sink, under the turn timeout."""
    deps = turn_deps(turn, executor=runtime.executor(), registry=registry)
    try:
        async with asyncio.timeout(turn.timeout):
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
                    sink.put(event, data)
    except TimeoutError:
        run.outcome = "error"
        sink.put("error", {"kind": "timeout", "message": "Turn timed out"})


async def _title(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    """Put the `title` event for a completed turn, bounded by `TITLE_TIMEOUT`."""
    text = "".join(run.text).strip()
    if turn.title is None or not text:
        return
    proposals = None
    try:
        proposals = await asyncio.wait_for(
            title_turn(turn.title, turn.roles, text, session_id=str(turn.session_id)),
            TITLE_TIMEOUT,
        )
    except TimeoutError:
        logger.warning("Title timed out", extra={"session_id": str(turn.session_id)})
    if proposals is not None:
        sink.put("title", proposals)


async def _compact(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    """Put the `compaction` event when the turn ended over `COMPACT_AT_TOKENS`.

    Summarises only the history the turn received, so the turn itself stays the
    raw tail. A timeout puts nothing and the next turn retries.
    """
    if run.messages is None or all(
        isinstance(entry, SummaryEntry) for entry in turn.history
    ):
        return
    try:
        history = to_history(turn.history)
        new = ModelMessagesTypeAdapter.validate_python(run.messages)
        over = context_tokens(history + new) >= COMPACT_AT_TOKENS
    except Exception:
        logger.warning(
            "Compaction skipped, history unreadable",
            exc_info=True,
            extra={"session_id": str(turn.session_id)},
        )
        return
    if not over:
        return
    try:
        text = await asyncio.wait_for(
            summarize(turn.roles, history, session_id=str(turn.session_id)),
            COMPACTION_TIMEOUT,
        )
    except TimeoutError:
        logger.warning(
            "Compaction timed out",
            exc_info=True,
            extra={"session_id": str(turn.session_id)},
        )
        return
    if text is not None:
        sink.put("compaction", {"summary": text})


async def _extras(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    await asyncio.gather(_title(turn, run, sink), _compact(turn, run, sink))


async def _extras_until_stop(
    turn: TurnInput, run: _Run, sink: TurnSink, stop: asyncio.Event
) -> None:
    """Run the extras, dropped as soon as the worker starts draining.

    The turn is already complete, so a drain must not hold it for the title or
    the summary and risk the grace cancelling it into INTERRUPTED.
    """
    extras = asyncio.create_task(_extras(turn, run, sink))
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({extras, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for pending in (extras, stopped):
            pending.cancel()
        await asyncio.gather(extras, stopped, return_exceptions=True)


async def _drive(
    turn: TurnInput,
    runtime: ExecRuntime,
    registry: BackendRegistry,
    sink: TurnSink,
    signals: JobSignals,
) -> None:
    """Run the turn, then its title and compaction, and settle the row."""
    run = _Run()
    forward = asyncio.create_task(_forward(turn, runtime, registry, sink, run))
    waited = await wait_for(forward, signals, sink.gone)
    if waited == "finished" and (forward.cancelled() or forward.exception()):
        logger.error(
            "Turn job failed",
            extra={"message_id": str(turn.message_id)},
            exc_info=None if forward.cancelled() else forward.exception(),
        )
        run.outcome = "error"
        sink.put("error", {"kind": "provider", "message": "Turn failed"})
    # A turn finishing while the worker drains skips the optional extras, and a
    # drain starting meanwhile ends them.
    if waited == "finished" and run.outcome == "complete" and not signals.stop.is_set():
        waited = await wait_for(
            asyncio.create_task(_extras_until_stop(turn, run, sink, signals.stop)),
            signals,
            sink.gone,
        )
    if waited == "gone":
        return
    if waited == "cancelled":
        run.outcome = "cancelled"
        sink.put("error", {"kind": "cancelled", "message": "Turn cancelled"})
    await sink.finish(run.outcome)


async def run_turn(
    job: JobRef,
    signals: JobSignals,
    *,
    log: TurnLog,
    runtime: ExecRuntime,
    registry: BackendRegistry,
) -> None:
    """Claim and run the turn of ``job.ref_id``, the `turn` kind's in-loop runner.

    A drain past the worker's grace cancels this task: the turn then settles
    INTERRUPTED with its parts kept, shielded so a second cancel cannot cut the
    write short, and the cancellation propagates.
    """
    begun = await asyncio.to_thread(begin_turn, job.ref_id)
    if begun is None:
        return
    if isinstance(begun, TurnRefused):
        await fail_turn(log, job.ref_id, "refused", begun.detail)
        return
    turn = begun if runtime.exec_allowed else replace(begun, exec=None)
    sink = TurnSink(log, turn.message_id)
    try:
        await _drive(turn, runtime, registry, sink, signals)
    except asyncio.CancelledError:
        await asyncio.shield(sink.finish("interrupted"))
        raise
    finally:
        await sink.aclose()
