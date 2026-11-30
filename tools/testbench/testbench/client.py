"""HTTP client for pypsa-app's session/turn/SSE protocol.

Speaks the public API only, no filesystem or database access. Works
against local mode (auth off) and server mode (cookie login) unchanged.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID

import httpx
from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path
    from types import TracebackType

    from testbench.config import BenchConfig

_STREAMING = "streaming"
# The settle event's first line: `Bundle verdict: <verdict> (submission N)`.
# A run also wakes the session mid-way (a job failed under --keep-going, a
# monitor expired); those event rows carry no verdict and are not a resume.
BUNDLE_VERDICT_RE = re.compile(r"^Bundle verdict:\s*(pass|fail|infra-error)\b", re.M)
_STREAMING_RETRY_WINDOW = 30.0
_STREAMING_RETRY_INTERVAL = 1.0
# How often a dropped events stream is reopened before the turn counts as
# lost; the turn itself carries on in the app either way.
_STREAM_REATTACHES = 3
_ALREADY_SET_UP = 409
_CONFLICT = 409
_NOT_FOUND = 404
_PROJECTS_PAGE_LIMIT = 500
_TASK_TERMINAL = frozenset({"SUCCESS", "FAILURE"})


class TokenTotals(BaseModel):
    """Token usage for one turn, or a running batch total."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __add__(self, other: TokenTotals) -> TokenTotals:
        return TokenTotals(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
        )


class ToolCall(BaseModel):
    """One stored tool-call part: the call id, its name, args and preview."""

    id: str
    name: str
    args: dict[str, Any] = {}
    summary: str = ""
    agent: str | None = None
    parent_id: str | None = None


class TurnResult(BaseModel):
    """One assistant turn, folded from its stored message parts.

    Carries no run ids of its own. Only a settle-event row's parts do,
    folded separately by `_run_ids_of`.
    """

    message_id: UUID
    status: str
    text: str
    tool_calls: list[str]
    # Each tool-call's own summary, keyed by tool name - the last call wins when
    # a name repeats. Lets a caller tell a successful call apart from a
    # rejected one without a second round trip, e.g. `_is_bundle_turn` reading
    # whether `submit_bundle`'s summary carries a `run_id`.
    tool_summaries: dict[str, str]
    # Every call in part order, with its id (for `AppClient.call`), agent and
    # parent, so a nested agent's calls can be shown under their dispatch.
    calls: list[ToolCall] = []
    # Session figures (`figure` parts: an upload the turn dropped into chat).
    figure_ids: list[str]
    # Project figure bundles (`custom-figure` parts: an app-drawn or scripted
    # chart stored under the project, rendered live from its figure.json).
    custom_figure_ids: list[str] = []
    # The report(s) the turn wrote to (`report-ref` parts).
    report_ids: list[str] = []
    tokens: TokenTotals


class CheckResult(BaseModel):
    """One artifacts/check call, its specs findings flattened to failure lines."""

    stage: str
    passed: bool
    specs: list[str]
    run_prefixes: list[str] = []


class TurnTimeout(Exception):  # noqa: N818, name fixed by the harness interface
    """A turn's event stream did not reach EOF within turn_timeout."""


class ResumeTimeout(Exception):  # noqa: N818, name fixed by the harness interface
    """No resume event arrived within run_timeout."""


class AppError(Exception):
    """A non-2xx app response, carrying its status and detail."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


class TurnInProgress(AppError):  # noqa: N818, an AppError subclass by design
    """The session already has a streaming turn (the app answered 409)."""


class TaskFailed(Exception):  # noqa: N818, name fixed by the harness interface
    """A background task (an upload, a clone) ended in FAILURE."""


def _detail_of(response: httpx.Response) -> str:
    """The response's error detail, the JSON "detail" field if present, else raw
    text.
    """
    try:
        body = response.json()
    except ValueError:
        return response.text
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])
    return response.text


_ADMIN_PAGE_SIZE = 500
_NO_ADMIN_STATUSES = frozenset({401, 403, 404})


def _raise_for_status(response: httpx.Response) -> None:
    if not response.is_success:
        raise AppError(response.status_code, _detail_of(response))


def text_of(parts: list[dict[str, Any]]) -> str:
    """Text parts joined with a newline, in order.

    Shared with `testbench.acting`, which extracts the same parts list from a raw
    message row before calling this.
    """
    return "\n".join(str(p.get("text", "")) for p in parts if p.get("type") == "text")


def _run_ids_of(parts: list[dict[str, Any]]) -> list[UUID]:
    """Every run-ref part's run id, in order.

    Only a settle-event row carries run-ref parts, so this is only ever
    called on an event row's parts.
    """
    return [UUID(str(p["run_id"])) for p in parts if p.get("type") == "run-ref"]


def jobs_of(body: Any) -> list[dict[str, Any]]:
    """The job rows of a `GET /runs/{id}/jobs` body: `{"jobs": [...], "rules":
    [...], "rulegraph": ...}` today, a bare list or `{"data": [...]}` tolerated."""
    rows = body.get("jobs", body.get("data")) if isinstance(body, dict) else body
    if not isinstance(rows, list):
        return []
    return [dict(row) for row in rows if isinstance(row, dict)]


def _fold(row: dict[str, Any]) -> TurnResult:
    """An AgentMessageResponse-shaped row into a TurnResult."""
    parts: list[dict[str, Any]] = row.get("parts", {}).get("parts", [])
    tool_call_parts = [p for p in parts if p.get("type") == "tool-call"]
    tool_calls = [str(p.get("name", "")) for p in tool_call_parts]
    tool_summaries = {
        str(p.get("name", "")): str(p.get("summary", "")) for p in tool_call_parts
    }
    calls = [
        ToolCall(
            id=str(p.get("id", "")),
            name=str(p.get("name", "")),
            args=dict(p.get("args") or {}),
            summary=str(p.get("summary", "")),
            agent=p.get("agent"),
            parent_id=p.get("parent_id"),
        )
        for p in tool_call_parts
    ]
    figure_ids = [str(p["figure_id"]) for p in parts if p.get("type") == "figure"]
    custom_figure_ids = [
        str(p["figure_id"]) for p in parts if p.get("type") == "custom-figure"
    ]
    report_ids = [str(p["report_id"]) for p in parts if p.get("type") == "report-ref"]
    tokens = TokenTotals(
        input=row.get("input_tokens") or 0,
        output=row.get("output_tokens") or 0,
        cache_read=row.get("cache_read_tokens") or 0,
        cache_write=row.get("cache_write_tokens") or 0,
    )
    return TurnResult(
        message_id=UUID(str(row["id"])),
        status=str(row["status"]),
        text=text_of(parts),
        tool_calls=tool_calls,
        tool_summaries=tool_summaries,
        calls=calls,
        figure_ids=figure_ids,
        custom_figure_ids=custom_figure_ids,
        report_ids=report_ids,
        tokens=tokens,
    )


def _fail_lines(verdict: dict[str, Any]) -> list[str]:
    """A Verdict's fail-level findings as "code: msg" lines."""
    findings: list[dict[str, Any]] = verdict.get("findings", [])
    return [
        f"{finding['code']}: {finding['msg']}"
        for finding in findings
        if finding.get("level") == "fail"
    ]


def _find_resume(
    rows: list[dict[str, Any]], known: set[UUID]
) -> tuple[str, list[UUID], TurnResult] | None:
    """The first unknown settle event whose paired assistant row is terminal.

    Returns the event's text, the run ids its own run-ref parts name, and
    the paired assistant turn. An unknown event row without a bundle verdict
    (a mid-run wake) is skipped, not returned: the settle event comes later.
    """
    known_str = {str(k) for k in known}
    for index, row in enumerate(rows):
        if row["role"] != "event" or row["id"] in known_str:
            continue
        event_parts: list[dict[str, Any]] = row.get("parts", {}).get("parts", [])
        event_text = text_of(event_parts)
        if BUNDLE_VERDICT_RE.search(event_text) is None:
            continue
        if index + 1 >= len(rows):
            return None
        assistant_row = rows[index + 1]
        still_streaming = assistant_row["status"] == _STREAMING
        if assistant_row["role"] != "assistant" or still_streaming:
            return None
        return event_text, _run_ids_of(event_parts), _fold(assistant_row)
    return None


async def iter_sse(
    response: httpx.Response,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Hand-rolled text/event-stream parser, yielding (event, data) frames."""
    event = "message"
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data_lines:
                yield event, json.loads("\n".join(data_lines))
            event = "message"
            data_lines = []
            continue
        if line.startswith("event:"):
            event = line.removeprefix("event:").strip()
        elif line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").strip())
    if data_lines:
        yield event, json.loads("\n".join(data_lines))


class AppClient:
    """Drives one pypsa-app instance over its public HTTP API."""

    def __init__(
        self, config: BenchConfig, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._config = config
        self._client = httpx.AsyncClient(
            base_url=config.app_url,
            headers={"Accept": "application/json"},
            transport=transport,
            # Bounds a wedged connection by default. The events stream
            # overrides this since asyncio.timeout(turn_timeout) governs it.
            timeout=30.0,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._client.aclose()

    async def login(self) -> None:
        """Bootstrap the first admin, or fall back to login on a warm stack.

        A no-op when the target has auth off (local mode or an unconfigured
        harness).
        """
        if not self._config.auth_enabled:
            return
        body = {
            "username": self._config.app_user,
            "email": self._config.app_email,
            "password": self._config.app_password,
        }
        response = await self._client.post("/api/v1/auth/setup", json=body)
        if response.status_code == _ALREADY_SET_UP:
            login_response = await self._client.post(
                "/api/v1/auth/login",
                json={
                    "identifier": self._config.app_user,
                    "password": self._config.app_password,
                },
            )
            _raise_for_status(login_response)
            return
        _raise_for_status(response)

    async def create_project(self, name: str) -> UUID:
        response = await self._client.post("/api/v1/projects/", json={"name": name})
        _raise_for_status(response)
        return UUID(str(response.json()["id"]))

    async def ensure_workflow(self, project_id: UUID) -> None:
        """Materialize the project's workflow clone, an existing one being fine too."""
        body: dict[str, str] = {"workflow": self._config.workflow_url}
        if self._config.workflow_ref is not None:
            body["ref"] = self._config.workflow_ref
        create_response = await self._client.post(
            f"/api/v1/projects/{project_id}/workflow", json=body
        )
        if create_response.status_code not in (202, 409):
            _raise_for_status(create_response)

        deadline = time.monotonic() + self._config.workflow_timeout
        while True:
            poll = await self._client.get(f"/api/v1/projects/{project_id}/workflow")
            _raise_for_status(poll)
            payload = poll.json()
            status = payload["status"]
            if status == "ready":
                return
            if status == "failed":
                msg = f"project {project_id} workflow clone failed: {payload['error']}"
                raise AppError(422, msg)
            if time.monotonic() >= deadline:
                msg = (
                    f"project {project_id} workflow still {status!r} after "
                    f"{self._config.workflow_timeout}s"
                )
                raise AppError(408, msg)
            await asyncio.sleep(self._config.poll_interval)

    async def create_session(
        self,
        project_id: UUID | None,
        name: str | None = None,
        *,
        model: str | None = None,
        instructions: str | None = None,
    ) -> dict[str, Any]:
        """Create a session, returning the app's full `AgentSessionResponse` row.

        `name` is omitted from the request body when `None` - the app's
        schema rejects an explicit null and defaults the name itself. No
        landing tile travels: a tile only seeds the user's first sentence.
        """
        body: dict[str, Any] = {
            "model": model,
            "project_id": str(project_id) if project_id is not None else None,
            "instructions": instructions,
        }
        if name is not None:
            body["name"] = name
        response = await self._client.post("/api/v1/agent/sessions/", json=body)
        _raise_for_status(response)
        row: dict[str, Any] = response.json()
        return row

    async def post_message(self, session_id: UUID, content: str) -> UUID:
        """Start a turn. 409 means a turn is still streaming: `TurnInProgress`."""
        response = await self._client.post(
            f"/api/v1/agent/sessions/{session_id}/messages", json={"content": content}
        )
        if response.status_code == _CONFLICT:
            raise TurnInProgress(response.status_code, _detail_of(response))
        _raise_for_status(response)
        return UUID(str(response.json()["message_id"]))

    async def fork_session(self, session_id: UUID, message_id: UUID) -> dict[str, Any]:
        """Branch a session at a message onto a copied project.

        Returns `{session, project, message_id}`, `message_id` set only for a
        fork at a user message. Raises `TurnInProgress` on 409.
        """
        response = await self._client.post(
            f"/api/v1/agent/sessions/{session_id}/fork",
            json={"message_id": str(message_id)},
        )
        if response.status_code == _CONFLICT:
            raise TurnInProgress(response.status_code, _detail_of(response))
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def session(self, session_id: UUID) -> dict[str, Any]:
        """The session row: `live_message_id`, `monitors`, ..."""
        response = await self._client.get(f"/api/v1/agent/sessions/{session_id}")
        _raise_for_status(response)
        row: dict[str, Any] = response.json()
        return row

    async def wait_for_turn(self, session_id: UUID, message_id: UUID) -> TurnResult:
        """Stream an already-started turn (a resume's `live_message_id`, say)
        to EOF, then fold its stored row."""
        await self._stream_turn(session_id, message_id)
        return await self._resolve_turn(session_id, message_id)

    async def send(self, session_id: UUID, content: str) -> TurnResult:
        """Post one message, stream its turn to EOF, then fold the stored row."""
        message_id = await self.post_message(session_id, content)
        await self._stream_turn(session_id, message_id)
        return await self._resolve_turn(session_id, message_id)

    async def stream_events(
        self, session_id: UUID, message_id: UUID
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """The turn's events SSE as (event, data) frames.

        No timeout of its own - idle time between frames can be long, so the
        caller (`_stream_turn`) bounds the whole call with asyncio.timeout.
        """
        url = f"/api/v1/agent/sessions/{session_id}/events"
        async with self._client.stream(
            "GET",
            url,
            params={"message": str(message_id)},
            timeout=httpx.Timeout(None),
        ) as response:
            if not response.is_success:
                # A streaming response is unread by default, so the body
                # must be read before it can be inspected.
                await response.aread()
                _raise_for_status(response)
            async for event, data in iter_sse(response):
                yield event, data

    async def _stream_turn(self, session_id: UUID, message_id: UUID) -> None:
        """Read the events stream to EOF. `done` is not the last frame.

        A stream the connection drops (`httpx.TransportError`, a ReadError
        mid-turn) is reopened: the turn runs on in the app, and a reopened
        stream replays it to its end."""
        try:
            async with asyncio.timeout(self._config.turn_timeout):
                for attempt in range(_STREAM_REATTACHES + 1):
                    try:
                        async for _event, _data in self.stream_events(
                            session_id, message_id
                        ):
                            pass
                    except httpx.TransportError:
                        if attempt == _STREAM_REATTACHES:
                            raise
                        await asyncio.sleep(_STREAMING_RETRY_INTERVAL)
                    else:
                        return
        except TimeoutError as exc:
            msg = f"turn {message_id} exceeded {self._config.turn_timeout}s"
            raise TurnTimeout(msg) from exc

    async def _resolve_turn(self, session_id: UUID, message_id: UUID) -> TurnResult:
        """Fold the assistant row, re-fetching briefly if it is still streaming.

        The stream closing does not guarantee the row is settled yet, so a
        short re-fetch window covers the gap between EOF and persistence.
        """
        deadline = time.monotonic() + _STREAMING_RETRY_WINDOW
        while True:
            row = await self._find_message(session_id, message_id)
            if row is not None and row["status"] != _STREAMING:
                return _fold(row)
            if time.monotonic() >= deadline:
                msg = f"message {message_id} still streaming after 30s"
                raise AppError(504, msg)
            await asyncio.sleep(_STREAMING_RETRY_INTERVAL)

    async def list_sessions(self) -> list[dict[str, Any]]:
        response = await self._client.get("/api/v1/agent/sessions/")
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def admin_sessions(
        self, page_size: int = _ADMIN_PAGE_SIZE
    ) -> list[dict[str, Any]] | None:
        """Every user's sessions, or `None` when the account has no admin rights.

        Pages `GET /api/v1/admin/sessions` until `meta.total` rows are in. A
        401, 403 or 404 (an older app without the route) means no admin
        rights; any other error raises. The raw `user_id` is dropped here, so
        the console never holds it.
        """
        rows: list[dict[str, Any]] = []
        while True:
            response = await self._client.get(
                "/api/v1/admin/sessions",
                params={"offset": len(rows), "limit": page_size},
            )
            if response.status_code in _NO_ADMIN_STATUSES:
                return None
            _raise_for_status(response)
            body = response.json()
            page: list[dict[str, Any]] = body["data"]
            rows.extend(
                {key: value for key, value in row.items() if key != "user_id"}
                for row in page
            )
            if not page or len(rows) >= body["meta"]["total"]:
                return rows

    async def messages(self, session_id: UUID) -> list[dict[str, Any]]:
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/messages"
        )
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def _find_message(
        self, session_id: UUID, message_id: UUID
    ) -> dict[str, Any] | None:
        for row in await self.messages(session_id):
            if row["id"] == str(message_id):
                return row
        return None

    async def wait_for_resume(
        self,
        session_id: UUID,
        known: set[UUID],
        on_poll: Callable[[], Awaitable[None]] | None = None,
    ) -> tuple[str, list[UUID], TurnResult]:
        """Poll until a fresh settle event's paired turn is terminal.

        `known` is the id set from before the bundle turn, so a resume already
        seen (or any other pre-existing event row) is never mistaken for the
        one this call is waiting on. The returned run ids are the settle
        event's own. `on_poll`, when given, runs once per poll before the
        sleep; whatever it raises ends the wait.
        """
        deadline = time.monotonic() + self._config.run_timeout
        while True:
            rows = await self.messages(session_id)
            found = _find_resume(rows, known)
            if found is not None:
                return found
            if time.monotonic() >= deadline:
                timeout = self._config.run_timeout
                msg = f"session {session_id} had no resume within {timeout}s"
                raise ResumeTimeout(msg)
            if on_poll is not None:
                await on_poll()
            await asyncio.sleep(self._config.poll_interval)

    async def message_ids(self, session_id: UUID) -> set[UUID]:
        return {UUID(str(row["id"])) for row in await self.messages(session_id)}

    async def artifact(self, session_id: UUID, name: str) -> str | None:
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/artifacts/{name}"
        )
        if response.status_code == _NOT_FOUND:
            return None
        _raise_for_status(response)
        return str(response.json()["content"])

    async def check_json(self, session_id: UUID, stage: str) -> dict[str, Any]:
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/artifacts/check",
            params={"stage": stage},
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def check(self, session_id: UUID, stage: str) -> CheckResult:
        body = await self.check_json(session_id, stage)
        return CheckResult(
            stage=str(body["stage"]),
            passed=bool(body["passed"]),
            specs=_fail_lines(body["specs"]),
            run_prefixes=[str(p) for p in body.get("run_prefixes", [])],
        )

    async def call(self, session_id: UUID, call_id: str) -> dict[str, Any]:
        """One tool call with its whole `result` (the list carries a preview)."""
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/calls/{call_id}"
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def tools(self, session_id: UUID) -> list[dict[str, Any]]:
        response = await self._client.get(f"/api/v1/agent/sessions/{session_id}/tools")
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def subagents(self, session_id: UUID) -> list[dict[str, Any]]:
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/subagents"
        )
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def knowledge(self, session_id: UUID, path: str) -> dict[str, Any]:
        """A Context-tab document (`instructions`, a card path, ...)."""
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/knowledge/{path}"
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def project_report(self, project_id: UUID) -> dict[str, Any]:
        """The project's Project report row, made on the first read."""
        response = await self._client.get(f"/api/v1/projects/{project_id}/report")
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def report(self, report_id: UUID) -> dict[str, Any]:
        """A report row with its `markdown`."""
        response = await self._client.get(f"/api/v1/reports/{report_id}")
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def create_report(
        self, project_id: UUID, name: str, markdown: str
    ) -> dict[str, Any]:
        """Create a markdown report in the project (shown in its Reports tab)."""
        response = await self._client.post(
            "/api/v1/reports/",
            json={"name": name, "project_id": str(project_id), "markdown": markdown},
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def update_report(
        self, report_id: UUID, name: str, markdown: str
    ) -> dict[str, Any]:
        """Replace a report's name and body (the app wants the `updated_at`
        the save is based on as its concurrency token)."""
        current = await self.report(report_id)
        response = await self._client.put(
            f"/api/v1/reports/{report_id}",
            json={
                "updated_at": current["updated_at"],
                "name": name,
                "markdown": markdown,
            },
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def project_figures(self, project_id: UUID) -> list[dict[str, Any]]:
        """The project's figure bundles (id plus meta) as the app lists them."""
        response = await self._client.get(f"/api/v1/projects/{project_id}/figures")
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def figure_json(self, project_id: UUID, figure_id: str) -> dict[str, Any]:
        response = await self._client.get(
            f"/api/v1/projects/{project_id}/figures/{figure_id}/figure.json"
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def figure_meta(self, project_id: UUID, figure_id: str) -> dict[str, Any]:
        response = await self._client.get(
            f"/api/v1/projects/{project_id}/figures/{figure_id}/meta.json"
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def upload_network(self, project_id: UUID, path: Path) -> str:
        """Upload a network file (.nc/.h5/.xlsx) into the project; returns the
        import task id to pass to `wait_task`.

        A freshly launched app answers `/version` before its task backend is
        up and refuses the upload with a 503 ("starting up, retry shortly")
        for a few seconds; that one answer is retried on `poll_interval`
        until `app_boot_timeout` passes."""
        deadline = time.monotonic() + self._config.app_boot_timeout
        while True:
            with path.open("rb") as fh:
                response = await self._client.post(
                    "/api/v1/networks/",
                    files={"file": (path.name, fh)},
                    data={"project_id": str(project_id)},
                )
            if (
                response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
                and time.monotonic() < deadline
            ):
                await asyncio.sleep(self._config.poll_interval)
                continue
            _raise_for_status(response)
            return str(response.json()["task_id"])

    async def wait_task(self, task_id: str) -> dict[str, Any]:
        """Poll a background task to SUCCESS, raising `TaskFailed` on FAILURE
        and `AppError(408)` past `workflow_timeout`."""
        deadline = time.monotonic() + self._config.workflow_timeout
        while True:
            response = await self._client.get(f"/api/v1/tasks/status/{task_id}")
            _raise_for_status(response)
            body: dict[str, Any] = response.json()
            state = str(body.get("state", ""))
            if state == "SUCCESS":
                return body
            if state == "FAILURE":
                reason = body.get("error") or body.get("message")
                msg = f"task {task_id} failed: {reason}"
                raise TaskFailed(msg)
            if time.monotonic() >= deadline:
                timeout = self._config.workflow_timeout
                msg = f"task {task_id} still {state!r} after {timeout}s"
                raise AppError(408, msg)
            await asyncio.sleep(self._config.poll_interval)

    async def configure_assistant(
        self, base_url: str, api_key: str, models: list[str]
    ) -> None:
        """Point a fresh instance's assistant at a provider and enable `models`,
        the first one as default, then wait until the app reports it ready.

        Two routes, in order: the connection (which drops every curated
        model), then one PATCH per model with the default starred last - the
        app otherwise stars the provider's first listed model on its own.
        """
        if not models:
            msg = "configure_assistant needs at least one model id"
            raise ValueError(msg)
        response = await self._client.put(
            "/api/v1/settings/agent-llm",
            json={"base_url": base_url, "api_key": api_key},
        )
        _raise_for_status(response)
        for model in models:
            response = await self._client.patch(
                "/api/v1/settings/agent-models", json={"id": model, "enabled": True}
            )
            _raise_for_status(response)
        response = await self._client.patch(
            "/api/v1/settings/agent-models",
            json={"id": models[0], "enabled": True, "default": True},
        )
        _raise_for_status(response)
        deadline = time.monotonic() + self._config.workflow_timeout
        while True:
            version = await self.version()
            if version.get("agent") == "ready" and models[0] in version.get(
                "agent_models", []
            ):
                return
            if time.monotonic() >= deadline:
                state, listed = version.get("agent"), version.get("agent_models")
                msg = f"assistant not ready: {state!r}, models {listed!r}"
                raise AppError(408, msg)
            await asyncio.sleep(self._config.poll_interval)

    async def run(self, run_id: str) -> dict[str, Any]:
        response = await self._client.get(f"/api/v1/runs/{run_id}")
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def run_status(self, run_id: UUID) -> str:
        body = await self.run(str(run_id))
        return str(body["status"])

    async def run_jobs(self, run_id: UUID) -> list[dict[str, Any]]:
        """The run's job rows (`RunJobResponse`), the per-job benchmark the
        budget ledger sums."""
        response = await self._client.get(f"/api/v1/runs/{run_id}/jobs")
        _raise_for_status(response)
        return jobs_of(response.json())

    async def run_config(self, run_id: UUID) -> str | None:
        """The config snapshot the run launched with, None when the app kept
        none (a bundle run's app-owned configfile is not snapshotted)."""
        response = await self._client.get(f"/api/v1/runs/{run_id}/config")
        if response.status_code == _NOT_FOUND:
            return None
        _raise_for_status(response)
        return response.text

    async def cancel_run(self, run_id: UUID) -> None:
        """Ask the app to cancel a run; a run already settled is not an error."""
        response = await self._client.post(f"/api/v1/runs/{run_id}/cancel")
        if response.status_code == HTTPStatus.CONFLICT:
            return
        _raise_for_status(response)

    async def figure_response(self, session_id: UUID, figure_id: str) -> httpx.Response:
        response = await self._client.get(
            f"/api/v1/agent/sessions/{session_id}/figures/{figure_id}"
        )
        _raise_for_status(response)
        return response

    async def figure(self, session_id: UUID, figure_id: str) -> bytes:
        response = await self.figure_response(session_id, figure_id)
        return response.content

    async def list_projects(self) -> list[dict[str, Any]]:
        # The app's PaginationParams defaults to 100 (max 500) - pass the max
        # so the New session dialog's project Select never silently truncates.
        response = await self._client.get(
            "/api/v1/projects/", params={"limit": _PROJECTS_PAGE_LIMIT}
        )
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()["data"]
        return rows

    async def version(self) -> dict[str, Any]:
        response = await self._client.get("/api/v1/version/")
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body
