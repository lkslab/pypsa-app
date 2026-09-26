"""Run agent turns in the background and buffer their events for the browser.

The buffer decouples event production from the SSE connection. A page reload
resubscribes and replays, and a closed tab does not kill the turn. In-memory
is fine for the single API process. Redis streams can replace this for
multi-process deployments behind the same interface.

`_build_payload` runs inside the try block below, so a failure there still
emits `error`/`done` and clears the registries the same as a stream failure.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from pypsa_app.backend.services.agent.session import FirstExchange

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    Network,
    Project,
    utcnow,
)
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.client import (
    AgentServiceError,
    TurnEvent,
    request_title,
    stream_turn,
)
from pypsa_app.backend.services.agent.errors import SubagentSessionError
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.llm import allowed_models, resolve_connection
from pypsa_app.backend.services.projects.git import (
    anchor_ref,
    commit_tree_of,
    diff_summary,
    snapshot_tree,
)
from pypsa_app.backend.services.projects.workdir import has_workflow
from pypsa_app.backend.services.projects.workflow import default_workflow_url
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.agent_token import mint_turn_token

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
    """

    def __init__(self) -> None:
        self._buffers: dict[uuid.UUID, TurnBuffer] = {}
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._last_app_url: str | None = None

    def get_buffer(self, message_id: uuid.UUID) -> TurnBuffer | None:
        return self._buffers.get(message_id)

    def cancel(self, message_id: uuid.UUID) -> bool:
        task = self._tasks.get(message_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def start(  # noqa: PLR0913 keyword-only turn context threaded to the payload
        self,
        *,
        session_id: uuid.UUID,
        message_id: uuid.UUID,
        user_id: uuid.UUID,
        history: list[dict[str, Any]],
        prompt: str,
        project_id: uuid.UUID,
        workdir: Path,
        workflow_url: str | None = None,
        model: str | None = None,
        instructions: str | None = None,
        active_skill: str | None = None,
        monitors: dict[str, Any] | None = None,
        app_url: str | None = None,
        subagent: dict[str, Any] | None = None,
    ) -> None:
        """Spawn the background task streaming one turn from the agent service."""
        # Resume turns start from the reconcile loop with no request in scope,
        # so they reuse the address the last interactive turn was reached on.
        if app_url is not None:
            self._last_app_url = app_url
        else:
            app_url = self._last_app_url
        buffer = TurnBuffer()
        self._buffers[message_id] = buffer
        task = asyncio.get_running_loop().create_task(
            _run_turn(
                session_id=session_id,
                message_id=message_id,
                user_id=user_id,
                history=history,
                prompt=prompt,
                project_id=project_id,
                workflow_url=workflow_url,
                workdir=workdir,
                model=model,
                instructions=instructions,
                active_skill=active_skill,
                monitors=monitors,
                app_url=app_url,
                subagent=subagent,
                buffer=buffer,
                registry=self,
            )
        )
        self._tasks[message_id] = task

    @property
    def active(self) -> frozenset[uuid.UUID]:
        """Message ids with a live task."""
        return frozenset(self._tasks)

    def task(self, message_id: uuid.UUID) -> asyncio.Task[None] | None:
        return self._tasks.get(message_id)


def _model_block(model: str | None, db: Session | None) -> dict[str, Any]:
    """Model and provider fields, from the instance-wide assistant connection."""
    connection = resolve_connection(db) if db is not None else None
    allowed = allowed_models(db) if db is not None else []
    if connection is None or not allowed:
        raise AgentServiceError(
            503, "No assistant model is configured. Ask an admin to enable one."
        )
    # A stale session choice degrades to the default rather than erroring.
    resolved_model = model if model in allowed else allowed[0]
    return {
        "model": resolved_model,
        "api_key": connection.api_key,
        "base_url": connection.base_url,
    }


def exec_payload() -> dict[str, Any] | None:
    """The turn payload's `exec` block, absent when exec is disabled instance-wide.

    Shared with the figure-regeneration flow, which needs the same block to
    hand the agent service's `/figures/run` route.
    """
    if not settings.agent_exec_active:
        return None
    return {
        "python": settings.agent_exec_python,
        "timeout": settings.agent_exec_timeout,
        "output_cap": settings.agent_exec_output_cap,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": settings.agent_dryrun_timeout,
    }


def project_networks_payload(
    db: Session, project_id: uuid.UUID
) -> list[dict[str, str]]:
    """A project's present networks (record on disk), as the agent-facing list.

    Shared with the figure-regeneration flow, which needs the same list to
    hand a bundle's script its read-only record mounts.
    """
    rows = db.query(Network).filter(Network.project_id == project_id).all()
    return [
        {"id": str(n.id), "name": n.name or "", "record_path": n.record_path}
        for n in rows
        if not n.record_missing
    ]


def _build_payload(  # noqa: PLR0913, PLR0917 aggregates the full turn context into one payload
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, Any]],
    project_id: uuid.UUID,
    workdir: Path,
    workflow_url: str | None = None,
    model: str | None = None,
    db: Session | None = None,
    *,
    prompt: str = "",
    instructions: str | None = None,
    active_skill: str | None = None,
    monitors: dict[str, Any] | None = None,
    app_url: str | None = None,
    subagent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Both URL settings are server-only, so local mode dials the address the
    # browser reached the app on.
    if settings.is_local and app_url:
        app_base_url = app_url
    else:
        app_base_url = settings.agent_app_url or settings.base_url
    exec_config = exec_payload()
    # Every session lives in a project, so this block is never absent. A
    # session with no db (the resolve-off-loop path always has one, only unit
    # tests exercise `_build_payload` directly with none) carries no networks
    # rather than querying one.
    networks: list[dict[str, str]] = []
    if db is not None:
        networks = project_networks_payload(db, project_id)
    project_info = {
        "project_id": str(project_id),
        "workflow_url": workflow_url,
        "workdir": str(workdir),
        "networks": networks,
    }
    payload = {
        "session_id": str(session_id),
        "message_id": str(message_id),
        "user_id": str(user_id),
        "prompt": prompt,
        "history": history,
        "instructions": instructions,
        "active_skill": active_skill,
        "monitors": monitors,
        "model": _model_block(model, db),
        "app": {
            "base_url": app_base_url,
            "turn_token": mint_turn_token(user_id, message_id),
        },
        "exec": exec_config,
        "project": project_info,
        "knowledge": {"root": str(settings.knowledge_path)},
    }
    if subagent is not None:
        payload["subagent"] = subagent
        payload["prompt"] = prompt or None
    return payload


# Event name -> (part type, fields copied from the event data). These events
# all just wrap a tool's back-channel reference into a display part.
_REF_PARTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "figure": ("figure", ("figure_id", "name", "caption", "media_type")),
    "plot": ("plot", ("kind", "network_id", "params", "directive")),
    "custom-figure": (
        "custom-figure",
        ("figure_id", "project_id", "title", "directive"),
    ),
}


class _PartsAccumulator:
    """Fold the event stream into the parts blob one message stores."""

    def __init__(self) -> None:
        self.parts: list[dict[str, Any]] = []
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.cache_read_tokens: int | None = None
        self.cache_write_tokens: int | None = None
        self.model_messages: list[dict[str, Any]] | None = None
        self.status = "complete"

    def take(self, event: TurnEvent) -> None:
        if event.event == "text-delta":
            if self.parts and self.parts[-1]["type"] == "text":
                self.parts[-1]["text"] += event.data.get("delta", "")
            else:
                self.parts.append({"type": "text", "text": event.data.get("delta", "")})
        elif event.event == "tool-call":
            self.parts.append(
                {
                    "type": "tool-call",
                    "id": event.data.get("id", ""),
                    "name": event.data.get("name", ""),
                    "args": event.data.get("args", {}),
                    "summary": "",
                }
            )
        elif event.event == "tool-result":
            for part in self.parts:
                if part["type"] == "tool-call" and part["id"] == event.data.get("id"):
                    part["summary"] = event.data.get("summary", "")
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
            self.status = "error"
        elif event.event == "output":
            self.parts.append({"type": "output", "envelope": event.data})

    def _take_ref_part(self, event: TurnEvent) -> None:
        """Append a `_REF_PARTS` chip, replacing a `figure`/`custom-figure`
        part sharing its `figure_id` instead of appending a second chip for
        the same edit or regenerate."""
        part_type, fields = _REF_PARTS[event.event]
        part = {"type": part_type} | {f: event.data.get(f, "") for f in fields}
        if event.event in ("figure", "custom-figure"):
            for i, existing in enumerate(self.parts):
                if existing["type"] == part_type and existing.get(
                    "figure_id"
                ) == part.get("figure_id"):
                    self.parts[i] = part
                    return
        self.parts.append(part)


async def _run_turn(  # noqa: PLR0913 keyword-only turn context threaded to the payload
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, Any]],
    prompt: str,
    project_id: uuid.UUID,
    workdir: Path,
    workflow_url: str | None,
    model: str | None,
    instructions: str | None,
    active_skill: str | None,
    monitors: dict[str, Any] | None,
    app_url: str | None,
    subagent: dict[str, Any] | None,
    buffer: TurnBuffer,
    registry: TurnRegistry,
) -> None:
    acc = _PartsAccumulator()
    cancelled = False
    payload: dict[str, Any] | None = None
    try:
        # A short-lived session just to resolve the LLM config in local mode.
        # Off the event loop, since resolution may fetch the provider's models.
        def _resolve_payload() -> dict[str, Any]:
            with new_session() as db:
                return _build_payload(
                    session_id,
                    message_id,
                    user_id,
                    history,
                    project_id,
                    workdir,
                    workflow_url,
                    model,
                    db,
                    prompt=prompt,
                    instructions=instructions,
                    active_skill=active_skill,
                    monitors=monitors,
                    app_url=app_url,
                    subagent=subagent,
                )

        payload = await asyncio.to_thread(_resolve_payload)
        async with asyncio.timeout(settings.agent_turn_timeout):
            async for event in stream_turn(payload):
                acc.take(event)
                # The terminal done is ours to emit, after the row is persisted
                # (see the finally below). The browser has no use for the
                # recorded messages, and they can be large, so that event never
                # joins the replay buffer either.
                if event.event not in ("done", "history"):
                    await buffer.append(event)
    except asyncio.CancelledError:
        # Drop the task from the registry before the next await so a
        # concurrent cancel() call can no longer re-cancel us mid-cleanup.
        registry._tasks.pop(message_id, None)  # noqa: SLF001 same-module registry internals
        cancelled = True
        acc.status = "cancelled"
        await buffer.append(
            TurnEvent("error", {"kind": "cancelled", "message": "Turn cancelled"})
        )
    except TimeoutError:
        registry._tasks.pop(message_id, None)  # noqa: SLF001 same-module registry internals
        acc.status = "error"
        await buffer.append(
            TurnEvent("error", {"kind": "timeout", "message": "Turn timed out"})
        )
    except AgentServiceError as e:
        registry._tasks.pop(message_id, None)  # noqa: SLF001 same-module registry internals
        acc.status = "error"
        await buffer.append(
            TurnEvent("error", {"kind": "service", "message": e.detail})
        )
    except Exception as e:
        registry._tasks.pop(message_id, None)  # noqa: SLF001 same-module registry internals
        logger.exception("Agent turn failed", extra={"message_id": str(message_id)})
        acc.status = "error"
        message = f"{type(e).__name__}: {e}"[:500]
        await buffer.append(
            TurnEvent("error", {"kind": "internal", "message": message})
        )
    finally:
        registry._tasks.pop(message_id, None)  # noqa: SLF001 same-module registry internals
        try:
            # Snapshot, persist, and only then the terminal done. A client acts
            # on done by refetching the message, so the row must already be
            # final by then, or it sees the "streaming" row it opened with and
            # falls back to the shimmer with the answer only in the database.
            # The snapshot goes first so both live replay and the stored blob
            # carry the card.
            await _emit_snapshot(session_id, message_id, acc, buffer)
            try:
                _persist(message_id, acc)
            except Exception:
                logger.exception(
                    "Failed to persist agent turn",
                    extra={"message_id": str(message_id)},
                )
            await buffer.append(TurnEvent("done", {}))
            # Titling runs after done but before close: done must never wait
            # on a model round-trip, but the title event (when one lands)
            # still has to reach the stream before it ends. Only the close is
            # what titling can delay here, by at most TITLE_TIMEOUT.
            if (
                payload is not None
                and acc.status == "complete"
                and any(p["type"] == "text" and p["text"] for p in acc.parts)
            ):
                await _title_turn(session_id, project_id, payload["model"], buffer)
            await buffer.close()
        finally:
            registry._buffers.pop(message_id, None)  # noqa: SLF001 same-module registry internals
    if cancelled:
        raise asyncio.CancelledError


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

        # Base is the latest earlier snapshotted turn, else the pin's tree.
        base = (
            db.query(AgentMessage)
            .filter(
                AgentMessage.session_id == session_id,
                AgentMessage.id != message_id,
                AgentMessage.tree_sha.isnot(None),
            )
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
) -> "tuple[FirstExchange | None, bool]":
    """The opening exchange and the project's current default-name flag, read
    off one session so both reflect the same instant. Mirrors `snapshot_turn`
    in opening its own session since it runs in a worker thread.

    Imports `session.py` lazily because that module's own import chain
    (through `monitors` -> `bundle` -> `runs.dispatch` -> `tasks`) reaches
    back into this module at load time, so a module-level import here would
    cycle.
    """
    from pypsa_app.backend.services.agent.session import first_exchange  # noqa: PLC0415

    with new_session() as db:
        exchange = first_exchange(db, session_id)
        if exchange is None:
            return None, False
        project = db.get(Project, project_id)
        return exchange, project is not None and project.name_is_default


async def _request_session_title(
    model_block: dict[str, Any], exchange: "FirstExchange", session_id: uuid.UUID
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
    model_block: dict[str, Any], exchange: "FirstExchange", project_id: uuid.UUID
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
    from pypsa_app.backend.services.agent.session import (  # noqa: PLC0415
        apply_generated_title,
    )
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
    buffer: TurnBuffer,
) -> None:
    """Name the session and, on its project's first exchange, the project
    too, appending the `title` event when at least one write lands.

    Never delays or fails the turn: an ineligible session, a request pair
    that misses the shared `TITLE_TIMEOUT`, or writes both guards refuse
    close the stream with no event, same as if titling had never run.
    """
    try:
        exchange, name_is_default = await asyncio.to_thread(
            _titling_context, session_id, project_id
        )
        if exchange is None:
            return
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


def _persist(message_id: uuid.UUID, acc: _PartsAccumulator) -> None:
    with new_session() as db:
        message = db.get(AgentMessage, message_id)
        if message is None:
            return
        message.parts = {"version": 1, "parts": acc.parts}
        message.status = acc.status
        message.completed_at = utcnow()
        message.input_tokens = acc.input_tokens
        message.output_tokens = acc.output_tokens
        message.model_messages = acc.model_messages
        message.cache_read_tokens = acc.cache_read_tokens
        message.cache_write_tokens = acc.cache_write_tokens
        db.commit()


TITLE_MAX_LENGTH = 80


class TurnInProgressError(DomainError):
    """Refused: another message in this session is still streaming."""

    status_code = 409


class AssistantUnavailableError(DomainError):
    """Refused: no LLM provider is configured for the caller."""

    status_code = 409


@dataclass(frozen=True)
class OpenedTurn:
    """The new assistant message id and the history payload for `TurnRegistry.start`."""

    message_id: uuid.UUID
    history: list[dict[str, Any]]
    monitors: dict[str, Any]


def derive_title(content: str) -> str:
    """A one-line session title from the first message."""
    title = " ".join(content.split())
    if len(title) > TITLE_MAX_LENGTH:
        title = title[: TITLE_MAX_LENGTH - 1] + "…"
    return title


def open_turn(
    db: Session,
    session: AgentSession,
    content: str,
) -> OpenedTurn:
    """The sync block of posting a message: validate, persist, and hand back
    what `TurnRegistry.start` needs.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, adds the user and
    streaming assistant messages, commits, and returns the assistant message
    id with the history `TurnRegistry.start` sends onward.

    Refuses a subagent's own child session outright: the resume path that
    carries its monitor's outcome to the parent never goes through here, so a
    posted user message on one is never legitimate.
    """
    # Local import: monitor_context's own import chain (monitors -> bundle ->
    # runs.dispatch -> tasks -> tasks.flows) imports exec_payload and
    # project_networks_payload back from this module, so importing it at
    # module scope re-enters this module mid-initialization and fails.
    from pypsa_app.backend.services.agent.monitors import (  # noqa: PLC0415
        monitor_context,
    )

    if session.subagent_name is not None:
        msg = "This session belongs to a subagent and is read-only."
        raise SubagentSessionError(msg)
    if agent_capability(db).state != "ready":
        msg = (
            "The assistant is not configured. Ask an admin to enable one in "
            "Admin > Models."
        )
        raise AssistantUnavailableError(msg)
    if any(m.status == "streaming" for m in session.messages):
        msg = "A turn is already running in this session"
        raise TurnInProgressError(msg)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    user_message = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": content}]},
    )
    assistant_message = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add_all([user_message, assistant_message])
    session.updated_at = utcnow()
    db.commit()
    db.refresh(session)

    return OpenedTurn(
        message_id=assistant_message.id,
        history=build_history(session),
        monitors=monitor_context(db, session),
    )
