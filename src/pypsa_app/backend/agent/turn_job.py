"""The worker's `turn` runner: claim the message row, run the turn, persist it.

`run_turn` is an in-loop runner (`agent.deps.InLoopRunner`). The turn ends as
`complete`, `error`, `cancelled` on the job's cancel flag, or with no write once
the row is gone. A task cancelled past the drain grace settles `interrupted`.
"""

import asyncio
import contextlib
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic_ai.messages import ModelMessagesTypeAdapter

from pypsa_app.backend.agent.board_parts import chart_ref_parts
from pypsa_app.backend.agent.compaction import (
    COMPACT_AT_TOKENS,
    context_tokens,
    summarize,
)
from pypsa_app.backend.agent.deps import JobRef, JobSignals, wait_for
from pypsa_app.backend.agent.figures import turn_request
from pypsa_app.backend.agent.loop import to_history, turn_deps, turn_events
from pypsa_app.backend.agent.title import title_turn
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.schemas.turn import SummaryEntry
from pypsa_app.backend.schemas.turn_events import (
    BoardEvent,
    FailureEvent,
    TextDeltaEvent,
)
from pypsa_app.backend.services.agent.figures.rank import (
    Committed,
    Plan,
    commit_plan,
    landed_boards,
    plan_figures,
)
from pypsa_app.backend.services.agent.turn_begin import TurnRefused, begin_turn
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_log import TurnLog
from pypsa_app.backend.services.agent.turn_sink import (
    Compacted,
    History,
    NewPart,
    TurnSink,
    fail_turn,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.runtime import ExecRuntime

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.schemas.turn_events import Outcome

logger = logging.getLogger(__name__)

# Bounds the titling.
TITLE_TIMEOUT = 15.0
# Bounds the summarising.
COMPACTION_TIMEOUT = 60.0
# How long the extras wait for the figure plan that began at turn start.
FIGURES_TIMEOUT = 4.0


class _Run:
    """What the forward task learned while running the turn."""

    def __init__(self) -> None:
        self.outcome: Outcome = "complete"
        self.text: list[str] = []
        # The turn's new messages, from its `history` event.
        self.messages: list[dict[str, Any]] | None = None
        # The figure ranker's plan, started beside the model (lkslab/pypsa-app#495).
        self.figures: asyncio.Task[Plan] | None = None
        # The tools the turn called, so a reply that drew figures gets no card.
        self.tool_names: set[str] = set()
        # A first exchange's titling, started beside the model from the prompt.
        self.title: asyncio.Task[None] | None = None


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
                async for event in events:
                    match event:
                        case History():
                            run.messages = event.messages
                        case FailureEvent():
                            run.outcome = "error"
                        case TextDeltaEvent():
                            run.text.append(event.delta)
                        case NewPart(part=ToolCallPart(name=name)):
                            run.tool_names.add(name)
                        case _:
                            pass
                    sink.put(event)
    except TimeoutError:
        run.outcome = "error"
        sink.put(FailureEvent(kind="timeout", message="Turn timed out"))


async def _propose_title(
    turn: TurnInput, sink: TurnSink, text: str, *, log_errors: bool = False
) -> None:
    """Put the `title` event `turn.title` proposes, bounded by `TITLE_TIMEOUT`."""
    assert turn.title is not None  # noqa: S101 - callers check the plan
    proposed = None
    try:
        proposed = await asyncio.wait_for(
            title_turn(turn.title, turn.roles, text, session_id=str(turn.session_id)),
            TITLE_TIMEOUT,
        )
    except TimeoutError:
        logger.warning("Title timed out", extra={"session_id": str(turn.session_id)})
    except Exception:
        # Beside the model nothing else catches it; the extras have their own net.
        if not log_errors:
            raise
        logger.exception("Title failed", extra={"session_id": str(turn.session_id)})
    if proposed is not None:
        sink.put(proposed)


def _first_title(turn: TurnInput, sink: TurnSink) -> asyncio.Task[None] | None:
    """The task naming a first exchange from its prompt, started at turn start so
    the project and session are named as soon as the first message is sent
    (the reply may be tool calls only, or never finish); None on other turns."""
    if turn.title is None or turn.title.kind != "first":
        return None
    return asyncio.create_task(_propose_title(turn, sink, "", log_errors=True))


async def _title(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    """Wait for the first title started at turn start, or run the drift check
    on the completed reply."""
    if run.title is not None:
        await run.title
        return
    text = "".join(run.text).strip()
    if turn.title is None or not text:
        return
    await _propose_title(turn, sink, text)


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


async def _committed_figures(turn: TurnInput, run: _Run) -> Committed | None:
    """The figure plan that began at turn start, committed; None when there
    was none, it came late or failed. The ref tier is held back on a turn
    that drew with `show_plots` (its cards are the chart's) and on the turn
    announcing a finished run: that turn's figures are the boards the run
    landed, which the client opens on the `board` events, with no card."""
    if run.figures is None:
        return None
    try:
        plan = await asyncio.wait_for(run.figures, FIGURES_TIMEOUT)
    except TimeoutError:
        logger.warning(
            "Figure plan late, skipped", extra={"session_id": str(turn.session_id)}
        )
        return None
    except Exception:
        logger.warning(
            "Figure plan failed, skipped",
            extra={"session_id": str(turn.session_id)},
            exc_info=True,
        )
        return None
    suppress_ref = "show_plots" in run.tool_names or bool(turn.event_run_ids)
    try:
        return await asyncio.to_thread(commit_plan, plan, suppress_ref=suppress_ref)
    except Exception:
        logger.warning(
            "Figure commit failed, skipped",
            extra={"session_id": str(turn.session_id)},
            exc_info=True,
        )
        return None


async def _landed_boards(turn: TurnInput) -> "dict[tuple[str, str], list[uuid.UUID]]":
    """On the turn announcing a finished run, the boards it landed that hold
    entries already (the seeds are background tasks: a board still empty is
    the client's board watch to catch up on); empty otherwise."""
    if not turn.event_run_ids:
        return {}
    try:
        return await asyncio.to_thread(
            landed_boards, turn.project_id, turn.event_networks, turn.event_run_ids
        )
    except Exception:
        logger.warning(
            "Landed boards not read, skipped",
            extra={"session_id": str(turn.session_id)},
            exc_info=True,
        )
        return {}


async def _figures(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    """Commit the figure plan that began at turn start and put, before the sink
    finishes, a `board` event per board that gained entries (either tier) or
    that a finished run landed, and the chart-ref part the ref tier fired.
    A late plan is dropped; nothing here fails the turn."""
    committed = await _committed_figures(turn, run)
    boards: dict[tuple[str, str], list[uuid.UUID]] = {}
    for entry in committed.entries if committed is not None else []:
        boards.setdefault((entry.scope_kind, entry.scope_id), []).append(entry.id)
    for scope, entry_ids in (await _landed_boards(turn)).items():
        boards.setdefault(scope, entry_ids)
    for (scope_kind, scope_id), entry_ids in boards.items():
        sink.put(
            BoardEvent(
                project_id=turn.project_id,
                scope_kind=scope_kind,
                scope_id=scope_id,
                entry_ids=entry_ids,
            )
        )
    if committed is None or committed.ref is None:
        return
    ref = committed.ref
    for part in chart_ref_parts(
        {
            "project_id": str(turn.project_id),
            "entries": [
                {
                    "entry_id": str(ref.id),
                    "scope_kind": ref.scope_kind,
                    "scope_id": ref.scope_id,
                    "title": ref.title,
                    "gist": ref.gist,
                }
            ],
        }
    ):
        sink.put(part)


async def _extras(turn: TurnInput, run: _Run, sink: TurnSink) -> None:
    await asyncio.gather(
        _title(turn, run, sink), _compact(turn, run, sink), _figures(turn, run, sink)
    )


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
            "Title, compaction or figures failed",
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
    """Run the turn (its first title and figure plan beside it), then the
    extras, and settle the row."""
    run = _Run()
    request = turn_request(turn)
    if request is not None:
        run.figures = asyncio.create_task(plan_figures(request))
    run.title = _first_title(turn, sink)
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
    for side in (run.figures, run.title):
        if side is not None and not side.done():
            side.cancel()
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
