"""HTTP client for pypsa-app's session and turn API."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID

import httpx
from pydantic import BaseModel

from testbench.app_routes import ROUTES, route

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path
    from types import TracebackType

    from pydantic_ai.usage import RunUsage

    from testbench.config import BenchConfig

_OPEN_STATUSES = frozenset({"queued", "streaming"})
_TURN_POLL_INTERVAL = 1.0
# The settle event's first line: `Bundle verdict: <verdict> (submission N)`.
# A run also wakes the session mid-way (a job failed under --keep-going, a
# monitor expired); those event rows carry no verdict and are not a resume.
BUNDLE_VERDICT_RE = re.compile(r"^Bundle verdict:\s*(pass|fail|infra-error)\b", re.M)
_ALREADY_SET_UP = 409
_CONFLICT = 409
_NOT_FOUND = 404
_PROJECTS_PAGE_LIMIT = 500
_TASK_TERMINAL = frozenset({"SUCCESS", "FAILURE"})

logger = logging.getLogger(__name__)


class TokenTotals(BaseModel):
    """Token usage for one turn, or a running batch total.

    `input` already includes the `cache_read` and `cache_write` tokens (the
    pydantic-ai and app span convention); pricing and caps rely on it.
    """

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @classmethod
    def from_usage(cls, usage: RunUsage) -> Self:
        """The totals of a pydantic-ai run."""
        return cls(
            input=usage.input_tokens,
            output=usage.output_tokens,
            cache_read=usage.cache_read_tokens,
            cache_write=usage.cache_write_tokens,
        )

    def __add__(self, other: TokenTotals) -> TokenTotals:
        return TokenTotals(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
        )


class AppCost(BaseModel):
    """A `cost` block of the app's API: what its ledger charged, in micro-units
    of the instance currency, and the resources it had no price for."""

    amount: int
    currency: str
    unpriced: list[str]

    @property
    def eur(self) -> float:
        """The amount as a decimal figure, in the currency the caller checked."""
        return self.amount / 1e6


def cost_of(body: Any) -> AppCost | None:
    """The `cost` block of a session view or run body, None from an older app."""
    block = body.get("cost") if isinstance(body, dict) else None
    return AppCost.model_validate(block) if isinstance(block, dict) else None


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
    # The turn's `chart` (inline definition) and `chart-ref` (board figure)
    # parts, verbatim and in part order.
    charts: list[dict[str, Any]] = []
    # The report(s) the turn wrote to (`report-ref` parts).
    report_ids: list[str] = []
    tokens: TokenTotals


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
    """A background job (a network conversion) ended in failure."""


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
_NO_ADMIN_STATUSES = frozenset({403, 404})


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
    """An `AgentMessageResponse` row of the session view into a TurnResult."""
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
    charts = [p for p in parts if p.get("type") in {"chart", "chart-ref"}]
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
        charts=charts,
        report_ids=report_ids,
        tokens=tokens,
    )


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
        still_open = assistant_row["status"] in _OPEN_STATUSES
        if assistant_row["role"] != "assistant" or still_open:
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
            # Bounds a wedged connection; `turn_timeout` bounds a whole turn.
            timeout=30.0,
        )
        self._login_lock = asyncio.Lock()
        # Bumped by every completed login: a request that saw a 401 re-logs in
        # only when no login finished since it was sent.
        self._login_generation = 0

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
        harness). Requests log in on their own; calling this up front only
        checks the credentials early.
        """
        async with self._login_lock:
            await self._login_locked()

    async def _login_locked(self) -> None:
        if not self._config.auth_enabled:
            return
        body = {
            "username": self._config.app_user,
            "email": self._config.app_email,
            "password": self._config.app_password,
        }
        response = await self._client.post(route("auth_setup"), json=body)
        if response.status_code == _ALREADY_SET_UP:
            login_response = await self._client.post(
                route("auth_login"),
                json={
                    "identifier": self._config.app_user,
                    "password": self._config.app_password,
                },
            )
            _raise_for_status(login_response)
        else:
            _raise_for_status(response)
        self._login_generation += 1

    async def _ensure_login(self) -> None:
        """Log in before the first request; a failed attempt is retried by the
        next request, so a client built while the app is down recovers."""
        if self._login_generation:
            return
        async with self._login_lock:
            if not self._login_generation:
                await self._login_locked()

    async def _relogin(self, seen: int, name: str) -> None:
        """Log in again after a 401, unless a login finished since `seen`."""
        async with self._login_lock:
            if self._login_generation == seen:
                logger.info("app answered 401 on %s, logging in again", name)
                await self._login_locked()

    async def _request(  # noqa: PLR0913 - one seam for every request shape
        self,
        name: str,
        *,
        path_params: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        body: Any = None,
        upload: tuple[str, Path] | None = None,
        headers: dict[str, str] | None = None,
        stream: bool = False,
        auth: bool = True,
    ) -> httpx.Response:
        """Send the request of route `name`, logged in.

        Logs in before the first request and, on a 401, logs in again and
        resends once; the second answer is returned whatever its status. With
        `auth` false (the public version probe) or auth off, no login happens.
        """
        method = ROUTES[name][0]
        url = route(name, **(path_params or {}))
        guarded = auth and self._config.auth_enabled

        async def attempt() -> httpx.Response:
            kwargs: dict[str, Any] = {
                "params": params,
                "json": body,
                "headers": headers,
            }
            if upload is None:
                request = self._client.build_request(method, url, **kwargs)
                return await self._client.send(request, stream=stream)
            # Reopened per attempt, so a retry resends the file from byte 0.
            field, path = upload
            with path.open("rb") as fh:
                request = self._client.build_request(
                    method, url, files={field: (path.name, fh)}, **kwargs
                )
                return await self._client.send(request, stream=stream)

        if guarded:
            await self._ensure_login()
        seen = self._login_generation
        response = await attempt()
        if not guarded or response.status_code != HTTPStatus.UNAUTHORIZED:
            return response
        if stream:
            await response.aread()
            await response.aclose()
        await self._relogin(seen, name)
        return await attempt()

    async def create_project(self, name: str) -> UUID:
        response = await self._request("project_create", body={"name": name})
        _raise_for_status(response)
        return UUID(str(response.json()["id"]))

    async def ensure_workflow(self, project_id: UUID) -> None:
        """Materialize the project's workflow clone, an existing one being fine too."""
        body: dict[str, str] = {"workflow": self._config.workflow_url}
        if self._config.workflow_ref is not None:
            body["ref"] = self._config.workflow_ref
        create_response = await self._request(
            "workflow_set", path_params={"project_id": str(project_id)}, body=body
        )
        if create_response.status_code not in (202, 409):
            _raise_for_status(create_response)

        deadline = time.monotonic() + self._config.workflow_timeout
        while True:
            poll = await self._request(
                "workflow_get", path_params={"project_id": str(project_id)}
            )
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
        response = await self._request("session_create", body=body)
        _raise_for_status(response)
        row: dict[str, Any] = response.json()
        return row

    async def post_message(self, session_id: UUID, content: str) -> UUID:
        """Start a turn. 409 means a turn is still streaming: `TurnInProgress`."""
        response = await self._request(
            "session_message",
            path_params={"session_id": str(session_id)},
            body={"content": content},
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
        response = await self._request(
            "session_fork",
            path_params={"session_id": str(session_id)},
            body={"message_id": str(message_id)},
        )
        if response.status_code == _CONFLICT:
            raise TurnInProgress(response.status_code, _detail_of(response))
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def session_cost(self, session_id: UUID) -> AppCost | None:
        return cost_of(await self.session_view(session_id))

    async def session_view(self, session_id: UUID) -> dict[str, Any]:
        """The `AgentSessionView` body: fields, monitors, messages, log head."""
        response = await self._request(
            "session_view", path_params={"session_id": str(session_id)}
        )
        _raise_for_status(response)
        view: dict[str, Any] = response.json()
        return view

    @asynccontextmanager
    async def stream_session(
        self, session_id: UUID
    ) -> AsyncIterator[AsyncIterator[tuple[str, dict[str, Any]]]]:
        """The session's `WireFrame` SSE as `(event, data)` frames.

        The stream starts at the log head, so a post right after loses no frames.
        """
        response = await self._request(
            "session_stream",
            path_params={"session_id": str(session_id)},
            headers={"Accept": "text/event-stream"},
            stream=True,
        )
        try:
            if not response.is_success:
                await response.aread()
                _raise_for_status(response)
            yield iter_sse(response)
        finally:
            await response.aclose()

    async def messages(self, session_id: UUID) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = (await self.session_view(session_id))["messages"]
        return rows

    async def live_message_id(self, session_id: UUID) -> UUID | None:
        """The last message still `queued` or `streaming`, if any."""
        for row in reversed(await self.messages(session_id)):
            if row["status"] in _OPEN_STATUSES:
                return UUID(str(row["id"]))
        return None

    async def wait_for_turn(self, session_id: UUID, message_id: UUID) -> TurnResult:
        """Poll until the message settles, then fold its row.

        Raises `TurnTimeout` past `turn_timeout`.
        """
        deadline = time.monotonic() + self._config.turn_timeout
        while True:
            row = await self._find_message(session_id, message_id)
            if row is not None and row["status"] not in _OPEN_STATUSES:
                return _fold(row)
            if time.monotonic() >= deadline:
                msg = f"turn {message_id} exceeded {self._config.turn_timeout}s"
                raise TurnTimeout(msg)
            await asyncio.sleep(_TURN_POLL_INTERVAL)

    async def send(self, session_id: UUID, content: str) -> TurnResult:
        """Post one message, poll its turn to the end, then fold the stored row."""
        message_id = await self.post_message(session_id, content)
        return await self.wait_for_turn(session_id, message_id)

    async def list_sessions(self) -> list[dict[str, Any]]:
        response = await self._request("sessions_list")
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def admin_sessions(
        self, page_size: int = _ADMIN_PAGE_SIZE
    ) -> list[dict[str, Any]] | None:
        """Every user's sessions, or `None` when the account has no admin rights.

        Pages the admin sessions listing until `meta.total` rows are in. A 403
        or 404 (an older app without the route) means no admin rights. A 401
        means not logged in: the request logs in again, and a 401 that
        survives it raises like any other error. The raw `user_id` is dropped
        here, so the console never holds it.
        """
        rows: list[dict[str, Any]] = []
        while True:
            response = await self._request(
                "admin_sessions",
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

    async def has_admin(self) -> bool:
        """Whether the account may use the admin routes, probed with one row."""
        response = await self._client.get(
            route("admin_sessions"), params={"offset": 0, "limit": 1}
        )
        if response.status_code in _NO_ADMIN_STATUSES:
            return False
        _raise_for_status(response)
        return True

    async def delete_project(self, project_id: UUID | str) -> None:
        """Delete a project; one already gone is not an error."""
        response = await self._client.delete(
            route("project_delete", project_id=str(project_id))
        )
        if response.status_code != HTTPStatus.NOT_FOUND:
            _raise_for_status(response)

    async def admin_delete_session(self, session_id: UUID | str) -> None:
        """Delete any user's session; one already gone is not an error."""
        response = await self._client.delete(
            route("admin_session_delete", session_id=str(session_id))
        )
        if response.status_code != HTTPStatus.NOT_FOUND:
            _raise_for_status(response)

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

    async def study(self, session_id: UUID) -> dict[str, Any] | None:
        """The session's open `StudyView`, None before a study exists."""
        response = await self._request(
            "session_study", path_params={"session_id": str(session_id)}
        )
        _raise_for_status(response)
        study: dict[str, Any] | None = response.json()["study"]
        return study

    async def topics(self, project_id: UUID) -> list[dict[str, Any]]:
        """The study topic tiles the project's model offers."""
        response = await self._request("topics", params={"project_id": str(project_id)})
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()
        return rows

    async def report(self, report_id: str) -> dict[str, Any]:
        """A report row with its `markdown`."""
        response = await self._request("report", path_params={"report_id": report_id})
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def board(
        self, project_id: UUID, scope_kind: str, scope_id: str
    ) -> dict[str, Any]:
        """The board of one scope: its `figures` carry each entry's definition."""
        response = await self._request(
            "board",
            path_params={"project_id": str(project_id), "scope_kind": scope_kind},
            params={"scope_id": scope_id},
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def create_report(
        self, project_id: UUID, name: str, markdown: str
    ) -> dict[str, Any]:
        """Create a markdown report in the project (shown in its Reports tab)."""
        response = await self._request(
            "report_create",
            body={"name": name, "project_id": str(project_id), "markdown": markdown},
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def update_report(
        self, report_id: UUID, name: str, markdown: str
    ) -> dict[str, Any]:
        """Replace a report's name and body (the app wants the `updated_at`
        the save is based on as its concurrency token)."""
        current = await self.report(str(report_id))
        response = await self._request(
            "report_update",
            path_params={"report_id": str(report_id)},
            body={
                "updated_at": current["updated_at"],
                "name": name,
                "markdown": markdown,
            },
        )
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def upload_network(self, project_id: UUID, path: Path) -> dict[str, Any]:
        """Upload a network file (.nc/.h5/.xlsx) into the project; returns the
        202 `NetworkEntry`, still `converting`, to pass to `wait_network`.

        A freshly launched app answers `/version` before its task backend is
        up and refuses the upload with a 503 ("starting up, retry shortly")
        for a few seconds; that one answer is retried on `poll_interval`
        until `app_boot_timeout` passes."""
        deadline = time.monotonic() + self._config.app_boot_timeout
        while True:
            response = await self._request(
                "networks_upload",
                path_params={"project_id": str(project_id)},
                upload=("file", path),
            )
            if (
                response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
                and time.monotonic() < deadline
            ):
                await asyncio.sleep(self._config.poll_interval)
                continue
            _raise_for_status(response)
            entry: dict[str, Any] = response.json()
            return entry

    async def wait_network(self, project_id: UUID, name: str) -> dict[str, Any]:
        """Poll until network `name` is `ready`.

        Raises `TaskFailed` on failure and `AppError(408)` past `workflow_timeout`.
        """
        deadline = time.monotonic() + self._config.workflow_timeout
        state = "missing"
        while True:
            response = await self._request(
                "networks_list", path_params={"project_id": str(project_id)}
            )
            _raise_for_status(response)
            entries: list[dict[str, Any]] = response.json()["data"]
            entry = next((e for e in entries if e["name"] == name), None)
            if entry is not None:
                state = str(entry["state"])
                if state == "ready":
                    return entry
                if state == "failed":
                    msg = f"network {name} failed: {entry.get('error')}"
                    raise TaskFailed(msg)
            if time.monotonic() >= deadline:
                timeout = self._config.workflow_timeout
                msg = f"network {name} still {state!r} after {timeout}s"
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
        response = await self._request(
            "agent_llm_set",
            body={"base_url": base_url, "api_key": api_key},
        )
        _raise_for_status(response)
        for model in models:
            response = await self._request(
                "agent_models_patch", body={"id": model, "enabled": True}
            )
            _raise_for_status(response)
        response = await self._request(
            "agent_models_patch",
            body={"id": models[0], "enabled": True, "default": True},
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
        response = await self._request("run_get", path_params={"run_id": str(run_id)})
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body

    async def run_cost(self, run_id: UUID) -> AppCost | None:
        return cost_of(await self.run(str(run_id)))

    async def run_status(self, run_id: UUID) -> str:
        body = await self.run(str(run_id))
        return str(body["status"])

    async def run_config(self, run_id: UUID) -> str | None:
        """The config snapshot the run launched with, None when the app kept
        none (a bundle run's app-owned configfile is not snapshotted)."""
        response = await self._request(
            "run_config", path_params={"run_id": str(run_id)}
        )
        if response.status_code == _NOT_FOUND:
            return None
        _raise_for_status(response)
        return response.text

    async def cancel_run(self, run_id: UUID) -> None:
        """Ask the app to cancel a run; a run already settled is not an error."""
        response = await self._request(
            "run_cancel", path_params={"run_id": str(run_id)}
        )
        if response.status_code == HTTPStatus.CONFLICT:
            return
        _raise_for_status(response)

    async def list_projects(self) -> list[dict[str, Any]]:
        # The app's PaginationParams defaults to 100 (max 500) - pass the max
        # so the New session dialog's project Select never silently truncates.
        response = await self._request(
            "projects_list", params={"limit": _PROJECTS_PAGE_LIMIT}
        )
        _raise_for_status(response)
        rows: list[dict[str, Any]] = response.json()["data"]
        return rows

    async def version(self) -> dict[str, Any]:
        response = await self._request("version", auth=False)
        _raise_for_status(response)
        body: dict[str, Any] = response.json()
        return body
