"""The worker's `turn` runner: claim the message row, run the turn, persist it.

`run_turn` is an in-loop runner (`inloop.InLoopRunner`) that makes one
`inloop.drive` call. The turn ends as `complete`, `error`, `cancelled` on the job's
cancel flag, or with no write once the row is gone. A task cancelled past the drain
grace settles `interrupted`.
"""

import asyncio
import contextlib
import logging
import uuid
from dataclasses import replace
from typing import Any

from pydantic_ai.messages import ModelMessagesTypeAdapter

from pypsa_app.backend.agent.compaction import (
    COMPACT_AT_TOKENS,
    context_tokens,
    summarize,
)
from pypsa_app.backend.agent.loop import to_history, turn_deps, turn_events
from pypsa_app.backend.agent.title import title_turn
from pypsa_app.backend.inloop import JobRef, JobSignals, Outcomes, drive
from pypsa_app.backend.schemas.turn import SummaryEntry
from pypsa_app.backend.schemas.turn_events import FailureEvent, Outcome, TextDeltaEvent
from pypsa_app.backend.services.agent.turn_begin import TurnRefused, begin_turn
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_log import TurnLog
from pypsa_app.backend.services.agent.turn_sink import (
    Compacted,
    History,
    TurnSink,
    fail_turn,
)
from runner.calls.runtime import CallSurface

logger = logging.getLogger(__name__)

# Bounds the titling.
TITLE_TIMEOUT = 15.0
# Bounds the summarising.
COMPACTION_TIMEOUT = 60.0


class _Run:
    """What the forward task learned while running the turn."""

    def __init__(self) -> None:
        self.outcome: Outcome = "complete"
        # The forward returned, so a cancel keeps the outcome.
        self.answered = False
        self.text: list[str] = []
        # The turn's new messages, from its `history` event.
        self.messages: list[dict[str, Any]] | None = None


async def _forward(
    turn: TurnInput,
    surface: CallSurface | None,
    sink: TurnSink,
    run: _Run,
) -> None:
    """Put the run's events on the sink, under the turn timeout."""
    deps = turn_deps(turn, surface)
    try:
        async with asyncio.timeout(turn.timeout):
            async with contextlib.aclosing(turn_events(turn, deps)) as events:
                async for event in events:
                    match event:
                        case History():
                            run.messages = event.messages
                        case FailureEvent():
                            run.outcome = "error"
                        case TextDeltaEvent():
                            run.text.append(event.delta)
                        case _:
                            pass
                    sink.put(event)
    except TimeoutError:
        run.outcome = "error"
        sink.put(FailureEvent(kind="timeout", message="Turn timed out"))


async def _title(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    """Put the `title` event for a completed turn, bounded by `TITLE_TIMEOUT`."""
    text = "".join(run.text).strip()
    if turn.title is None or not text:
        return
    proposed = None
    try:
        async with asyncio.timeout(TITLE_TIMEOUT):
            proposed = await title_turn(
                turn.title, turn.roles, text, session_id=str(turn.session_id)
            )
    except TimeoutError:
        logger.warning("Title timed out", extra={"session_id": str(turn.session_id)})
    if proposed is not None:
        sink.put(proposed)


async def _compact(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    """Put the `compaction` event when the turn ended over `COMPACT_AT_TOKENS`.

    A timeout puts nothing and the next turn retries.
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
        async with asyncio.timeout(COMPACTION_TIMEOUT):
            text = await summarize(turn.roles, history, session_id=str(turn.session_id))
    except TimeoutError:
        logger.warning(
            "Compaction timed out",
            exc_info=True,
            extra={"session_id": str(turn.session_id)},
        )
        return
    if text is not None:
        sink.put(Compacted(text))


async def _extras(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    await asyncio.gather(_title(turn, run, sink), _compact(turn, run, sink))


async def _extras_until_stop(
    turn: TurnInput, run: _Run, sink: TurnSink, stop: asyncio.Event
) -> None:
    """Run the extras, dropped once the worker drains."""
    extras = asyncio.create_task(_extras(turn, run, sink))
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({extras, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for pending in (extras, stopped):
            pending.cancel()
        results = await asyncio.gather(extras, stopped, return_exceptions=True)
    if isinstance(results[0], Exception):
        logger.error(
            "Title or compaction failed",
            extra={"session_id": str(turn.session_id)},
            exc_info=results[0],
        )


async def _begin(ref_id: uuid.UUID, *, log: TurnLog, exec_on: bool) -> TurnInput | None:
    """Claim the turn, or fail it as refused, and drop exec the worker cannot run."""
    begun = await asyncio.to_thread(begin_turn, ref_id)
    if begun is None:
        return None
    if isinstance(begun, TurnRefused):
        await fail_turn(log, ref_id, FailureEvent(kind="refused", message=begun.detail))
        return None
    return begun if exec_on else replace(begun, exec=None)


async def _run(
    turn: TurnInput,
    sink: TurnSink,
    signals: JobSignals,
    *,
    surface: CallSurface | None,
    state: _Run,
) -> Outcome:
    """Run the turn, then its title and compaction, and return its outcome."""
    try:
        await _forward(turn, surface, sink, state)
    except Exception:
        logger.exception("Turn job failed", extra={"message_id": str(turn.message_id)})
        state.outcome = "error"
        sink.put(FailureEvent(kind="provider", message="Turn failed"))
    state.answered = True
    # A drain skips the optional extras, or ends them if it starts meanwhile.
    if state.outcome == "complete" and not signals.stop.is_set():
        await _extras_until_stop(turn, state, sink, signals.stop)
    return state.outcome


async def run_turn(
    job: JobRef,
    signals: JobSignals,
    *,
    log: TurnLog,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> None:
    """Claim and run the turn of ``job.ref_id``, the `turn` kind's in-loop runner."""
    state = _Run()

    async def run(turn: TurnInput, sink: TurnSink, signals: JobSignals) -> Outcome:
        return await _run(turn, sink, signals, surface=exec, state=state)

    async def begin(ref_id: uuid.UUID) -> TurnInput | None:
        return await _begin(ref_id, log=log, exec_on=exec is not None)

    await drive(
        job,
        signals,
        kind="turn",
        begin=begin,
        sink=lambda turn: TurnSink(log, turn.message_id, parts=turn.parts),
        run=run,
        outcomes=Outcomes(
            error="error",
            drain="interrupted",
            cancel=lambda: state.outcome if state.answered else "cancelled",
        ),
    )
