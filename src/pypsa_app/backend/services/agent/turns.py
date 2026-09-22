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
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession, Project
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.services.agent.client import (
    AgentServiceError,
    TurnEvent,
    stream_turn,
)
from pypsa_app.backend.services.agent.landing import landing_state
from pypsa_app.backend.services.agent.stage import study_stage
from pypsa_app.backend.services.project_workdir import has_workflow_clone
from pypsa_app.backend.services.runtime_settings import agent_llm_config
from pypsa_app.backend.services.workdir_git import (
    anchor_ref,
    commit_tree_of,
    diff_summary,
    snapshot_tree,
)
from pypsa_app.backend.services.workspace import workspace_status
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.agent_token import mint_turn_token

logger = logging.getLogger(__name__)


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
        app_url: str | None = None,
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
                app_url=app_url,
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


def _model_block(
    model: str | None, db: Session | None, user_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Model and provider fields, per-user config layered over the env default."""
    config = agent_llm_config(db, user_id) if db is not None else None
    if config is not None:
        allowed, api_key, base_url = config.models, config.api_key, config.base_url
    else:
        allowed = settings.resolved_agent_models
        api_key = settings.agent_llm_api_key
        base_url = settings.agent_llm_base_url
    if not allowed:
        raise AgentServiceError(
            503, "No assistant model is configured. Set a model list in Settings."
        )
    # A stale session choice degrades to the default rather than erroring.
    resolved_model = model if model in allowed else allowed[0]
    return {"model": resolved_model, "api_key": api_key, "base_url": base_url}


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
    app_url: str | None = None,
) -> dict[str, Any]:
    # Both URL settings are server-only, so local mode dials the address the
    # browser reached the app on.
    if settings.is_local and app_url:
        app_base_url = app_url
    else:
        app_base_url = settings.agent_app_url or settings.base_url
    exec_config = None
    if settings.agent_exec_active:
        exec_config = {
            "python": settings.agent_exec_python,
            "timeout": settings.agent_exec_timeout,
            "output_cap": settings.agent_exec_output_cap,
            "default_repo_url": settings.default_workflow_repo,
            "dryrun_timeout": settings.agent_dryrun_timeout,
        }
    # Every session lives in a project, so this block is never absent.
    project = db.get(Project, project_id) if db is not None else None
    # The landing state Bob reads: read here too, so the resume turn after a
    # handover lists the networks the handover just promoted.
    landing = landing_state(db, project, session_id) if db and project else None
    project_info = {
        "project_id": str(project_id),
        "workflow_url": workflow_url,
        "workdir": str(workdir),
        "stage": _stage(db, project_id, session_id),
        # Read here rather than passed in, so a resumed turn sees the clone as
        # it stands now, not as it stood when the turn was started.
        "workspace_status": workspace_status(project) if project else "absent",
        "workspace_error": project.workspace_error if project else None,
        "networks": landing.networks if landing else [],
        "specs": landing.specs if landing else None,
    }
    return {
        "session_id": str(session_id),
        "message_id": str(message_id),
        "user_id": str(user_id),
        "prompt": prompt,
        "history": history,
        "instructions": instructions,
        "active_skill": active_skill,
        "model": _model_block(model, db, user_id),
        "app": {
            "base_url": app_base_url,
            "turn_token": mint_turn_token(user_id, message_id),
        },
        "exec": exec_config,
        "project": project_info,
        "knowledge": {"root": str(settings.knowledge_path)},
    }


def _stage(db: Session | None, project_id: uuid.UUID, session_id: uuid.UUID) -> Stage:
    """The study's stage for the payload; scoping without a db to read it from."""
    if db is None:
        return "scoping"
    project = db.get(Project, project_id)
    if project is None:
        return "scoping"
    return study_stage(db, project, session_id)


# Event name -> (part type, fields copied from the event data). These three
# events all just wrap a tool's back-channel reference into a display part.
_REF_PARTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "report-created": ("report-ref", ("report_id", "name")),
    "run-created": ("run-ref", ("run_id", "name")),
    "figure": ("figure", ("figure_id", "name", "caption", "media_type")),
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
        self.status = "complete"

    def take(self, event: TurnEvent) -> None:
        if event.event == "text-delta":
            if self.parts and self.parts[-1]["type"] == "text":
                self.parts[-1]["text"] += event.data.get("delta", "")
            else:
                self.parts.append({"type": "text", "text": event.data.get("delta", "")})
        elif event.event == "tool-call":
            self.parts.append(_tool_call_part(event.data))
        elif event.event == "tool-result":
            for part in self.parts:
                if part["type"] == "tool-call" and part["id"] == event.data.get("id"):
                    part["summary"] = event.data.get("summary", "")
                    # The whole return, for the Context tab's call detail. The
                    # message list's schema drops it, so only the call route
                    # serves it.
                    if "result" in event.data:
                        part["result"] = event.data["result"]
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

    def _take_ref_part(self, event: TurnEvent) -> None:
        """Append a `_REF_PARTS` chip, replacing a `figure` part sharing its
        `figure_id` instead of appending a second chip for the same edit."""
        part_type, fields = _REF_PARTS[event.event]
        part = {"type": part_type} | {f: event.data.get(f, "") for f in fields}
        if event.event == "figure":
            for i, existing in enumerate(self.parts):
                if existing["type"] == "figure" and existing.get(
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
    app_url: str | None,
    buffer: TurnBuffer,
    registry: TurnRegistry,
) -> None:
    acc = _PartsAccumulator()
    cancelled = False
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
                    app_url=app_url,
                )

        payload = await asyncio.to_thread(_resolve_payload)
        async with asyncio.timeout(settings.agent_turn_timeout):
            async for event in stream_turn(payload):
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
        if project is None or not has_workflow_clone(project):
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


def _persist(message_id: uuid.UUID, acc: _PartsAccumulator) -> None:
    with new_session() as db:
        message = db.get(AgentMessage, message_id)
        if message is None:
            return
        message.parts = {"version": 1, "parts": acc.parts}
        message.status = acc.status
        message.input_tokens = acc.input_tokens
        message.output_tokens = acc.output_tokens
        message.model_messages = acc.model_messages
        message.cache_read_tokens = acc.cache_read_tokens
        message.cache_write_tokens = acc.cache_write_tokens
        db.commit()
