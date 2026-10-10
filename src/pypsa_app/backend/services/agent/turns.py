"""Run agent turns in the background and buffer their events for the browser.

The buffer decouples event production from the SSE connection. A page reload
resubscribes and replays, and a closed tab does not kill the turn. In-memory
is fine for the single API process. Redis streams can replace this for
multi-process deployments behind the same interface.

Enrichment (``build_turn_request``, from ``turn_spec.py``) runs inside the try
block below, so a failure there still emits `error`/`done` and clears the
registries the same as a stream failure.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from agent_contract.schemas import role_config
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import has_workflow
from pypsa_app.backend.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    MessageStatus,
    Project,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.services.agent.client import (
    TurnEvent,
    request_title,
    stream_turn,
)
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.agent.retitle import maybe_retitle
from pypsa_app.backend.services.agent.session import (
    FirstExchange,
    apply_generated_title,
    first_exchange,
)
from pypsa_app.backend.services.agent.skills import record_loads
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_spec import (
    TurnRequest,
    TurnSpec,
    build_turn_request,
)
from pypsa_app.backend.services.projects.git import (
    anchor_ref,
    commit_tree_of,
    diff_summary,
    snapshot_tree,
)
from pypsa_app.backend.services.projects.workflow import (
    WorkflowStatusInfo,
    workflow_status,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

TITLE_TIMEOUT: float = 15.0


class TurnBuffer:
    """Append-only event list with replay-then-tail subscription."""

    def __init__(self) -> None:
        self._events: list[TurnEvent] = []
        self._cond = asyncio.Condition()
        self._closed = False

    async def append(self, event: TurnEvent) -> None:
        async with self._cond:
            self._events.append(event)
            self._cond.notify_all()

    async def close(self) -> None:
        async with self._cond:
            self._closed = True
            self._cond.notify_all()

    async def subscribe(self) -> AsyncIterator[TurnEvent]:
        index = 0
        while True:
            async with self._cond:
                while index >= len(self._events) and not self._closed:
                    await self._cond.wait()
                if index >= len(self._events) and self._closed:
                    return
                event = self._events[index]
                index += 1
            yield event


class TurnRegistry:
    """The live turn buffers and tasks for one API process.

    A process-wide singleton lives on ``app.state.turns``, reached from routes
    through ``api/deps.get_turn_registry``. Two instances never see each
    other's turns, which is the point: a test builds its own.

    ``turn_open.start_turn`` reserves a buffer before the streaming row
    commits. A cancel landing before the spawn is recorded on the reservation.
    """

    def __init__(self) -> None:
        self._buffers: dict[uuid.UUID, TurnBuffer] = {}
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        # Reserved but not started yet, each with whether a cancel arrived.
        self._reserved: dict[uuid.UUID, bool] = {}

    def get_buffer(self, message_id: uuid.UUID) -> TurnBuffer | None:
        return self._buffers.get(message_id)

    def reserve(self, message_id: uuid.UUID) -> None:
        """Hold an empty buffer for a turn whose row is about to commit."""
        self._buffers[message_id] = TurnBuffer()
        self._reserved[message_id] = False

    async def release(self, message_id: uuid.UUID) -> None:
        """Drop a reservation that never started, ending its subscribers with done."""
        self._reserved.pop(message_id, None)
        buffer = self._buffers.pop(message_id, None)
        if buffer is not None:
            await buffer.append(TurnEvent("done", {}))
            await buffer.close()

    def cancel_requested(self, message_id: uuid.UUID) -> bool:
        return self._reserved.get(message_id, False)

    def cancel(self, message_id: uuid.UUID) -> bool:
        if message_id in self._reserved:
            self._reserved[message_id] = True
            return True
        task = self._tasks.get(message_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def start(self, spec: TurnSpec) -> None:
        """Spawn the background task streaming one turn from the agent service,
        into its reserved buffer or a fresh one."""
        self._reserved.pop(spec.message_id, None)
        buffer = self._buffers.setdefault(spec.message_id, TurnBuffer())
        task = asyncio.get_running_loop().create_task(_run_turn(spec, buffer, self))
        self._tasks[spec.message_id] = task

    @property
    def active(self) -> frozenset[uuid.UUID]:
        """Message ids with a live task."""
        return frozenset(self._tasks)

    def task(self, message_id: uuid.UUID) -> asyncio.Task[None] | None:
        return self._tasks.get(message_id)


# Event name -> (part type, fields copied from the event data). These events
# all just wrap a tool's back-channel reference into a display part.
_REF_PARTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "report-ref": ("report-ref", ("report_id", "name")),
    "figure": ("figure", ("figure_id", "name", "caption", "media_type")),
    "plot": ("plot", ("kind", "network_id", "params", "directive")),
    "custom-figure": (
        "custom-figure",
        ("figure_id", "project_id", "title", "directive"),
    ),
}


def _tool_call_part(data: dict[str, Any]) -> dict[str, Any]:
    """A `tool-call` event as the part it is stored as.

    A nested agent's call carries its attribution (the subagent's name and
    the dispatching call's id); the outer agent's own calls stay as they
    were stored before.
    """
    part = {
        "type": "tool-call",
        "id": data.get("id", ""),
        "name": data.get("name", ""),
        "args": data.get("args", {}),
        "summary": "",
    }
    for key in ("agent", "parent_id"):
        if data.get(key):
            part[key] = data[key]
    return part


def _streamed(event: TurnEvent) -> TurnEvent:
    """The event as the browser sees it: a tool result without its whole return."""
    if event.event == "tool-result" and "result" in event.data:
        data = {k: v for k, v in event.data.items() if k != "result"}
        return TurnEvent(event.event, data)
    return event


class _PartsAccumulator:
    """Fold the event stream into the parts blob one message stores."""

    def __init__(self) -> None:
        self.parts: list[dict[str, Any]] = []
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.cache_read_tokens: int | None = None
        self.cache_write_tokens: int | None = None
        self.model_messages: list[dict[str, Any]] | None = None
        self.status: MessageStatus = MessageStatus.COMPLETE
        self.error: str | None = None
        # Keyed by event id, only ended delegations persist.
        self.delegations: dict[str, dict[str, Any]] = {}

    def fail(self, message: str) -> None:
        """Settle as an error, keeping the line the chat shows for it."""
        self.status = MessageStatus.ERROR
        self.error = message

    def take(self, event: TurnEvent) -> None:
        if event.event == "text-delta":
            if self.parts and self.parts[-1]["type"] == "text":
                self.parts[-1]["text"] += event.data.get("delta", "")
            else:
                self.parts.append({"type": "text", "text": event.data.get("delta", "")})
        elif event.event == "tool-call":
            self.parts.append(_tool_call_part(event.data))
        elif event.event == "tool-result":
            self._take_tool_result(event)
        elif event.event in ("delegation-start", "delegation-end"):
            self._take_delegation(event)
        elif event.event in _REF_PARTS:
            self._take_ref_part(event)
        elif event.event == "usage":
            self.input_tokens = event.data.get("input_tokens")
            self.output_tokens = event.data.get("output_tokens")
            self.cache_read_tokens = event.data.get("cache_read_tokens")
            self.cache_write_tokens = event.data.get("cache_write_tokens")
        elif event.event == "history":
            self.model_messages = event.data.get("messages")
        elif event.event == "error":
            self.fail(event.data.get("message") or "The turn failed")
        elif event.event == "output":
            self.parts.append({"type": "output", "envelope": event.data})

    def _take_tool_result(self, event: TurnEvent) -> None:
        """Fold a tool's result onto the call part it answers."""
        for part in self.parts:
            if part["type"] == "tool-call" and part["id"] == event.data.get("id"):
                part["summary"] = event.data.get("summary", "")
                # The whole return, for the Context tab's call detail. The
                # message list's schema drops it, so only the call route
                # serves it.
                if "result" in event.data:
                    part["result"] = event.data["result"]

    def _take_delegation(self, event: TurnEvent) -> None:
        call_id = event.data.get("id", "")
        if event.event == "delegation-start":
            self.delegations[call_id] = {
                "agent": event.data.get("agent", ""),
                "parent_call_id": event.data.get("parent_id"),
                "input": event.data.get("input"),
                "started_at": utcnow(),
            }
        elif call_id in self.delegations:
            self.delegations[call_id] |= {
                "status": event.data.get("status", "failed"),
                "partial": event.data.get("partial", False),
                "output": event.data.get("output"),
                "error": event.data.get("error"),
                "usage": event.data.get("usage") or {},
                "finished_at": utcnow(),
            }

    def _take_ref_part(self, event: TurnEvent) -> None:
        """Append a `_REF_PARTS` chip, replacing a `figure`/`custom-figure`
        part sharing its `figure_id` (one chip per edit or regenerate) and
        a `report-ref` sharing its `report_id` (one report link per turn,
        however many edits it made) instead of appending a second chip."""
        part_type, fields = _REF_PARTS[event.event]
        part = {"type": part_type} | {f: event.data.get(f, "") for f in fields}
        key = {
            "figure": "figure_id",
            "custom-figure": "figure_id",
            "report-ref": "report_id",
        }.get(event.event)
        if key is not None:
            for i, existing in enumerate(self.parts):
                if existing["type"] == part_type and existing.get(key) == part.get(key):
                    self.parts[i] = part
                    return
        self.parts.append(part)


async def _workflow_state(project_id: uuid.UUID) -> WorkflowStatusInfo | None:
    """The project's workflow status for the turn payload, None without a row.

    Async where `_build_payload` is not: a checkout that has not landed is
    read off the latest clone flow run, which only Prefect's client knows.
    Best effort, a failed read leaves the turn reading `absent` rather than
    failing it.
    """

    def _load() -> Project | None:
        with new_session() as db:
            return db.get(Project, project_id)

    project = await asyncio.to_thread(_load)
    if project is None:
        return None
    try:
        return await workflow_status(project)
    except Exception:
        logger.warning(
            "Could not read the workflow status for a turn",
            exc_info=True,
            extra={"project_id": str(project_id)},
        )
        return None


async def _run_turn(spec: TurnSpec, buffer: TurnBuffer, registry: TurnRegistry) -> None:
    acc = _PartsAccumulator()
    cancelled = False
    request: TurnRequest | None = None
    try:
        # A short-lived session just to resolve the LLM config in local mode.
        # Off the event loop, since resolution may fetch the provider's models.
        def _build_request() -> TurnRequest:
            with new_session() as db:
                return build_turn_request(db, spec, workflow=workflow)

        # Read when the turn runs rather than when it was started, so a
        # resumed turn sees the clone as it stands now.
        workflow = await _workflow_state(spec.project_id)
        request = await asyncio.to_thread(_build_request)
        async with asyncio.timeout(settings.agent_turn_timeout):
            async for event in stream_turn(request):
                acc.take(event)
                # The terminal done is ours to emit, after the row is persisted
                # (see the finally below). The browser has no use for the
                # recorded messages, and they can be large, so that event never
                # joins the replay buffer either; a tool result's whole return
                # is stored with the part and served by the call route, so the
                # stream carries the preview alone.
                if event.event not in ("done", "history"):
                    await buffer.append(_streamed(event))
    except asyncio.CancelledError:
        # Drop the task from the registry before the next await so a
        # concurrent cancel() call can no longer re-cancel us mid-cleanup.
        registry._tasks.pop(spec.message_id, None)  # noqa: SLF001 same-module registry internals
        cancelled = True
        acc.status = MessageStatus.CANCELLED
        await buffer.append(
            TurnEvent("error", {"kind": "cancelled", "message": "Turn cancelled"})
        )
    except TimeoutError:
        registry._tasks.pop(spec.message_id, None)  # noqa: SLF001 same-module registry internals
        acc.fail("Turn timed out")
        await buffer.append(
            TurnEvent("error", {"kind": "timeout", "message": "Turn timed out"})
        )
    except AgentServiceError as e:
        registry._tasks.pop(spec.message_id, None)  # noqa: SLF001 same-module registry internals
        acc.fail(e.detail)
        await buffer.append(
            TurnEvent("error", {"kind": "service", "message": e.detail})
        )
    except Exception as e:
        registry._tasks.pop(spec.message_id, None)  # noqa: SLF001 same-module registry internals
        logger.exception(
            "Agent turn failed", extra={"message_id": str(spec.message_id)}
        )
        message = f"{type(e).__name__}: {e}"[:500]
        acc.fail(message)
        await buffer.append(
            TurnEvent("error", {"kind": "internal", "message": message})
        )
    finally:
        registry._tasks.pop(spec.message_id, None)  # noqa: SLF001 same-module registry internals
        try:
            # Snapshot, persist, and only then the terminal done. A client acts
            # on done by refetching the message, so the row must already be
            # final by then, or it sees the "streaming" row it opened with and
            # falls back to the shimmer with the answer only in the database.
            # The snapshot goes first so both live replay and the stored blob
            # carry the card.
            await _emit_snapshot(spec.session_id, spec.message_id, acc, buffer)
            try:
                _persist(spec, acc)
            except Exception:
                logger.exception(
                    "Failed to persist agent turn",
                    extra={"message_id": str(spec.message_id)},
                )
            # Read the opening exchange before a follow-up turn can add to
            # the session, then open that follow-up before `done`, so the
            # client's refetch on done already finds its streaming row.
            titling = await _titling_snapshot(spec, request, acc)
            await buffer.append(TurnEvent("done", {}))
            await _title_then_close(spec, request, titling, acc, buffer)
        finally:
            registry._buffers.pop(spec.message_id, None)  # noqa: SLF001 same-module registry internals
    if cancelled:
        raise asyncio.CancelledError


async def _titling_snapshot(
    spec: TurnSpec, request: TurnRequest | None, acc: _PartsAccumulator
) -> tuple[FirstExchange, bool] | None:
    """The opening exchange to title from, when an answered turn is still it.

    None for a turn that is not titled at all (no request, not complete, no
    text) or a session past its first exchange. A failed read titles nothing.
    """
    if (
        request is None
        or acc.status is not MessageStatus.COMPLETE
        or not any(p["type"] == "text" and p["text"] for p in acc.parts)
    ):
        return None
    try:
        exchange, name_is_default = await asyncio.to_thread(
            _titling_context, spec.session_id, spec.project_id
        )
    except Exception:
        logger.warning(
            "Reading the titling context failed",
            extra={"session_id": str(spec.session_id)},
            exc_info=True,
        )
        return None
    return None if exchange is None else (exchange, name_is_default)


async def _title_then_close(
    spec: TurnSpec,
    request: TurnRequest | None,
    titling: tuple[FirstExchange, bool] | None,
    acc: _PartsAccumulator,
    buffer: TurnBuffer,
) -> None:
    """Title an answered turn from its snapshot, then close the buffer.

    Titling may delay only the close, by at most TITLE_TIMEOUT, never `done`.
    The close survives a cancellation mid-titling.
    """
    try:
        if (
            request is not None
            and acc.status is MessageStatus.COMPLETE
            and any(p["type"] == "text" and p["text"] for p in acc.parts)
        ):
            await _title_by_source(spec, request, titling, acc, buffer)
    finally:
        await buffer.close()


def _title_source(session_id: uuid.UUID) -> TitleSource | None:
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        return None if session is None else session.title_source


async def _title_by_source(
    spec: TurnSpec,
    request: TurnRequest,
    titling: tuple[FirstExchange, bool] | None,
    acc: _PartsAccumulator,
    buffer: TurnBuffer,
) -> None:
    """Dispatch the answered turn on how the session was last named: a
    DERIVED name gets its first generated title (from the exchange snapshot
    read before `done`), a GENERATED one a staleness check, a user-set one
    nothing."""
    try:
        source = await asyncio.to_thread(_title_source, spec.session_id)
    except Exception:
        logger.warning(
            "Titling failed",
            extra={"session_id": str(spec.session_id)},
            exc_info=True,
        )
        return
    if source == TitleSource.DERIVED:
        if titling is None:
            return
        await _title_turn(
            spec.session_id,
            spec.project_id,
            role_config(request.roles, "title").model_dump(),
            titling,
            buffer,
        )
    elif source == TitleSource.GENERATED:
        assistant_text = "".join(
            p["text"] for p in acc.parts if p["type"] == "text" and p["text"]
        )
        await maybe_retitle(
            spec.session_id,
            spec.project_id,
            request.roles,
            assistant_text,
            buffer,
            TITLE_TIMEOUT,
        )


async def _emit_snapshot(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    acc: _PartsAccumulator,
    buffer: TurnBuffer,
) -> None:
    """Snapshot the tree off-thread and emit the change card, never failing the turn."""
    try:
        card = await asyncio.to_thread(snapshot_turn, session_id, message_id)
        if card is not None:
            acc.parts.append(card)
            await buffer.append(TurnEvent("change-card", card))
    except Exception:
        logger.exception(
            "Failed to snapshot agent turn",
            extra={"message_id": str(message_id)},
        )


def snapshot_turn(
    session_id: uuid.UUID, message_id: uuid.UUID
) -> dict[str, Any] | None:
    """Snapshot the workflow tree at turn end, store its SHA, and diff to a card.

    Opens its own session since it runs in a worker thread. Degrades to a no-op
    (returns None) when the session has no project or no local workflow clone.
    Stores the snapshot on the message either way, but only returns a change-card
    dict when the tree moved from the previous turn's base.
    """
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        project = session.project if session is not None else None
        if project is None or not has_workflow(project):
            return None

        to_tree = snapshot_tree(project)
        anchor_ref(project, f"turns/{message_id}", to_tree)
        message = db.get(AgentMessage, message_id)
        if message is not None:
            message.tree_sha = to_tree

        # Base is the latest snapshot from before this turn's prompt (superseded
        # attempts included: their edits are real disk state), so a regenerated
        # reply diffs from the base the replaced one used. Else the pin's tree.
        base_filter = [
            AgentMessage.session_id == session_id,
            AgentMessage.id != message_id,
            AgentMessage.tree_sha.isnot(None),
        ]
        prompt = (
            db.get(AgentMessage, message.prompt_id)
            if message is not None and message.prompt_id is not None
            else None
        )
        if prompt is not None:
            base_filter.append(AgentMessage.created_at < prompt.created_at)
        base = (
            db.query(AgentMessage)
            .filter(*base_filter)
            .order_by(AgentMessage.created_at.desc())
            .first()
        )
        from_tree = base.tree_sha if base is not None else None
        if from_tree is None and project.workflow_sha:
            from_tree = commit_tree_of(project, project.workflow_sha)
        db.commit()

        if from_tree is None or from_tree == to_tree:
            return None
        # Inside the session, since the workdir is resolved off the project row.
        files = diff_summary(project, from_tree, to_tree)

    return {
        "type": "change-card",
        "files": [
            {
                "path": f.path,
                "status": f.status,
                "additions": f.additions,
                "deletions": f.deletions,
            }
            for f in files
        ],
        "from_tree": from_tree,
        "to_tree": to_tree,
    }


def _titling_context(
    session_id: uuid.UUID, project_id: uuid.UUID
) -> tuple[FirstExchange | None, bool]:
    """The opening exchange and the project's current default-name flag, read
    off one session so both reflect the same instant. Mirrors `snapshot_turn`
    in opening its own session since it runs in a worker thread."""
    with new_session() as db:
        exchange = first_exchange(db, session_id)
        if exchange is None:
            return None, False
        project = db.get(Project, project_id)
        return exchange, project is not None and project.name_is_default


async def _request_session_title(
    model_block: dict[str, Any], exchange: FirstExchange, session_id: uuid.UUID
) -> str | None:
    """Best-effort session-title request. Any failure, including a timeout
    the shared budget imposes, is swallowed with a WARNING carrying the
    session id and returns ``None`` instead of raising, so a sibling request
    under the same `asyncio.gather` is never cancelled by this one."""
    try:
        return await request_title(
            {
                "model": model_block,
                "user_text": exchange.user_text,
                "assistant_text": exchange.assistant_text,
                "kind": "session",
            }
        )
    except Exception:
        logger.warning(
            "Session title failed",
            extra={"session_id": str(session_id)},
            exc_info=True,
        )
        return None


async def _request_project_title(
    model_block: dict[str, Any], exchange: FirstExchange, project_id: uuid.UUID
) -> str | None:
    """The project-title counterpart of `_request_session_title`, same
    best-effort shape."""
    try:
        return await request_title(
            {
                "model": model_block,
                "user_text": exchange.user_text,
                "assistant_text": exchange.assistant_text,
                "kind": "project",
            }
        )
    except Exception:
        logger.warning(
            "Project title failed",
            extra={"project_id": str(project_id)},
            exc_info=True,
        )
        return None


def _apply_generated_names(
    session_id: uuid.UUID,
    project_id: uuid.UUID,
    session_title: str | None,
    project_title: str | None,
) -> tuple[str | None, str | None]:
    """Write both guarded names off one session, skipping a writer whose
    request never produced a title. A guard refusal (the session or project
    was renamed meanwhile) yields ``None`` for that side without raising."""
    from pypsa_app.backend.services.projects.project import (  # noqa: PLC0415
        apply_generated_project_name,
    )

    with new_session() as db:
        applied_session = (
            apply_generated_title(db, session_id, session_title)
            if session_title is not None
            else None
        )
        applied_project = (
            apply_generated_project_name(db, project_id, project_title)
            if project_title is not None
            else None
        )
        return applied_session, applied_project


async def _title_turn(
    session_id: uuid.UUID,
    project_id: uuid.UUID,
    model_block: dict[str, Any],
    titling: tuple[FirstExchange, bool],
    buffer: TurnBuffer,
) -> None:
    """Name the session and, on its project's first exchange, the project
    too, appending the `title` event when at least one write lands.

    Never delays or fails the turn: an ineligible session, a request pair
    that misses the shared `TITLE_TIMEOUT`, or writes both guards refuse
    close the stream with no event, same as if titling had never run.
    """
    exchange, name_is_default = titling
    try:
        try:
            async with asyncio.timeout(TITLE_TIMEOUT):
                if name_is_default:
                    session_title, project_title = await asyncio.gather(
                        _request_session_title(model_block, exchange, session_id),
                        _request_project_title(model_block, exchange, project_id),
                    )
                else:
                    session_title = await _request_session_title(
                        model_block, exchange, session_id
                    )
                    project_title = None
        except TimeoutError:
            logger.warning(
                "Titling timed out",
                extra={"session_id": str(session_id), "project_id": str(project_id)},
                exc_info=True,
            )
            return

        if session_title is None and project_title is None:
            return

        applied_session, applied_project = await asyncio.to_thread(
            _apply_generated_names, session_id, project_id, session_title, project_title
        )
        if applied_session is None and applied_project is None:
            return
        await buffer.append(
            TurnEvent(
                "title",
                {
                    "session_title": applied_session,
                    "project_name": applied_project,
                    "project_id": str(project_id),
                },
            )
        )
    except Exception:
        logger.warning(
            "Titling failed",
            extra={"session_id": str(session_id), "project_id": str(project_id)},
            exc_info=True,
        )


def _persist(spec: TurnSpec, acc: _PartsAccumulator) -> None:
    """Settle the turn's row with everything it produced, through the guard.

    On a lost guard nothing is written, delegations included, and a WARNING
    makes the race visible.
    """
    with new_session() as db:
        parts: dict[str, Any] = {"version": 1, "parts": acc.parts}
        if acc.error is not None:
            parts["error"] = acc.error
        won = settle_message(
            db,
            spec.message_id,
            acc.status,
            parts=parts,
            input_tokens=acc.input_tokens,
            output_tokens=acc.output_tokens,
            cache_read_tokens=acc.cache_read_tokens,
            cache_write_tokens=acc.cache_write_tokens,
            model_messages=acc.model_messages,
        )
        if not won:
            logger.warning(
                "Agent turn lost its final write",
                extra={"message_id": str(spec.message_id)},
            )
            return
        if acc.status is MessageStatus.COMPLETE:
            session = db.get(AgentSession, spec.session_id)
            if session is not None:
                record_loads(session, acc.parts)
        for entry in acc.delegations.values():
            if "finished_at" not in entry:
                continue
            usage = entry["usage"]
            db.add(
                AgentRun(
                    session_id=spec.session_id,
                    message_id=spec.message_id,
                    agent=entry["agent"],
                    parent_call_id=entry["parent_call_id"],
                    input=entry["input"],
                    output=entry["output"],
                    status=entry["status"],
                    error=entry["error"],
                    requests=usage.get("requests", 0),
                    input_tokens=usage.get("input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0),
                    cache_read_tokens=usage.get("cache_read_tokens", 0),
                    cache_write_tokens=usage.get("cache_write_tokens", 0),
                    started_at=entry["started_at"],
                    finished_at=entry["finished_at"],
                )
            )
        db.commit()
