"""The worker's `turn` runner: claim the message row, run the turn, persist it.

`run_turn` is an in-loop runner (`agent.deps.InLoopRunner`). The turn ends as
`complete`, `error`, `cancelled` on the job's cancel flag, or with no write once
the row is gone. A task cancelled past the drain grace settles `interrupted`.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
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
from pypsa_app.backend.schemas.agent import ChartPart, ReportRefPart, ToolCallPart
from pypsa_app.backend.schemas.turn import SummaryEntry
from pypsa_app.backend.schemas.turn_events import (
    FailureEvent,
    TextDeltaEvent,
    ToolResultEvent,
    UsageEvent,
    WireEvent,
)
from pypsa_app.backend.services.agent.turn_begin import TurnRefused, begin_turn
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_log import TurnLog
from pypsa_app.backend.services.agent.turn_sink import (
    Compacted,
    DelegationEnd,
    History,
    NewPart,
    TitleProposed,
    TurnSignal,
    TurnSink,
    fail_turn,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.runtime import ExecRuntime

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.turn_events import Outcome

logger = logging.getLogger(__name__)

# Bounds the titling.
TITLE_TIMEOUT = 15.0
# Bounds the summarising.
COMPACTION_TIMEOUT = 60.0


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _as_naive_utc(value: Any) -> datetime:
    """A naive UTC datetime from an ISO string or epoch number, now if unusable."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return _now()
        return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, UTC).replace(tzinfo=None)
    return _now()


def _failure(data: dict[str, Any]) -> FailureEvent:
    return FailureEvent(
        kind="budget" if data.get("kind") == "budget" else "provider",
        message=data.get("message", ""),
        status=data.get("status"),
    )


def _tool_call(data: dict[str, Any]) -> NewPart:
    return NewPart(
        ToolCallPart(
            type="tool-call",
            id=data.get("id", ""),
            name=data.get("name", ""),
            args=data.get("args", {}),
            agent=data.get("agent"),
            parent_id=data.get("parent_id"),
        )
    )


def _chart(data: dict[str, Any]) -> NewPart:
    fields = {k: data[k] for k in ("project_id", "definition", "title", "directive")}
    return NewPart(ChartPart.model_validate({"type": "chart", **fields}))


def _report_ref(data: dict[str, Any]) -> NewPart:
    return NewPart(
        ReportRefPart.model_validate(
            {"type": "report-ref", "report_id": data["report_id"], "name": data["name"]}
        )
    )


def _usage(data: dict[str, Any]) -> UsageEvent:
    return UsageEvent(
        input_tokens=data.get("input_tokens") or 0,
        output_tokens=data.get("output_tokens") or 0,
        cache_read_tokens=data.get("cache_read_tokens") or 0,
        cache_write_tokens=data.get("cache_write_tokens") or 0,
    )


def _delegation_end(data: dict[str, Any]) -> DelegationEnd:
    usage = data.get("usage") or {}
    return DelegationEnd(
        call_id=data.get("id", ""),
        agent=data.get("agent", ""),
        parent_call_id=data.get("parent_id", ""),
        input=data.get("input") or {},
        output=data.get("output"),
        status=data.get("status", "failed"),
        error=data.get("error"),
        requests=usage.get("requests", 0),
        input_tokens=usage.get("input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        cache_read_tokens=usage.get("cache_read_tokens", 0),
        cache_write_tokens=usage.get("cache_write_tokens", 0),
        started_at=_as_naive_utc(data.get("started_at")),
    )


# Producer event name -> its typed event. `delegation-start` and `done` are dropped.
_TYPED: dict[str, Callable[[dict[str, Any]], WireEvent | TurnSignal]] = {
    "text-delta": lambda d: TextDeltaEvent(delta=d.get("delta", "")),
    "usage": _usage,
    "error": _failure,
    "tool-call": _tool_call,
    "chart": _chart,
    "report-ref": _report_ref,
    "tool-result": lambda d: ToolResultEvent(
        id=d.get("id", ""), summary=d.get("summary", ""), touched=[]
    ),
    "compaction": lambda d: Compacted(d["summary"]),
    "title": lambda d: TitleProposed(d.get("session_title"), d.get("project_name")),
    "history": lambda d: History(d["messages"]),
    "delegation-end": _delegation_end,
}


def _typed(name: str, data: dict[str, Any]) -> WireEvent | TurnSignal | None:
    """The typed event of one producer tuple, None for those that are dropped.

    Transitional: Task 5 has the agent yield typed events and deletes this.
    """
    build = _TYPED.get(name)
    return build(data) if build is not None else None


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
                    if event == "error":
                        run.outcome = "error"
                    elif event == "history":
                        run.messages = data["messages"]
                    elif event == "text-delta" and "agent" not in data:
                        run.text.append(str(data.get("delta", "")))
                    typed = _typed(event, data)
                    if typed is not None:
                        sink.put(typed)
    except TimeoutError:
        run.outcome = "error"
        sink.put(FailureEvent(kind="timeout", message="Turn timed out"))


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
        sink.put(
            TitleProposed(proposals.get("session_title"), proposals.get("project_name"))
        )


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
        sink.put(FailureEvent(kind="provider", message="Turn failed"))
    # A drain skips the optional extras, or ends them if it starts meanwhile.
    if waited == "finished" and run.outcome == "complete" and not signals.stop.is_set():
        waited = await wait_for(
            asyncio.create_task(_extras_until_stop(turn, run, sink, signals.stop)),
            signals,
            sink.gone,
        )
        # The answer is complete, so a cancel only ends the extras.
        if waited == "cancelled":
            waited = "finished"
    if waited == "gone":
        return
    if waited == "cancelled":
        run.outcome = "cancelled"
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

    A drain past the grace settles the turn INTERRUPTED under shield, then re-raises.
    """
    begun = await asyncio.to_thread(begin_turn, job.ref_id)
    if begun is None:
        return
    if isinstance(begun, TurnRefused):
        await fail_turn(
            log, job.ref_id, FailureEvent(kind="refused", message=begun.detail)
        )
        return
    turn = begun if runtime.exec_allowed else replace(begun, exec=None)
    sink = TurnSink(log, turn.message_id, parts=turn.parts)
    try:
        await _drive(turn, runtime, registry, sink, signals)
    except asyncio.CancelledError:
        await asyncio.shield(sink.finish("interrupted"))
        raise
    finally:
        await sink.aclose()
