"""In-memory stand-in for pypsa-app's session and turn API.

Plugs into httpx.MockTransport via ``FakeApp().transport``.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx

from testbench.client import TokenTotals

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_SETUP = re.compile(r"^/api/v1/auth/setup$")
_LOGIN = re.compile(r"^/api/v1/auth/login$")
_VERSION = re.compile(r"^/api/v1/version/$")
_PROJECTS = re.compile(r"^/api/v1/projects/$")
_WORKFLOW = re.compile(r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/workflow$")
_SESSIONS = re.compile(r"^/api/v1/agent/sessions/$")
_MESSAGES = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/messages$")
_FORK = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/fork$")
_STREAM = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/stream$")
_STUDY = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/study$")
_BOARD = re.compile(
    r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/boards/(?P<kind>[^/]+)$"
)
_RUN = re.compile(r"^/api/v1/runs/(?P<rid>[0-9a-fA-F-]{36})$")
_RUN_CONFIG = re.compile(r"^/api/v1/runs/(?P<rid>[0-9a-fA-F-]{36})/config$")
_ADMIN_SESSIONS = re.compile(r"^/api/v1/admin/sessions$")
_ADMIN_SESSION = re.compile(r"^/api/v1/admin/sessions/(?P<sid>[0-9a-fA-F-]{36})$")
_PROJECT = re.compile(r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})$")
_SESSION = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})$")
_LLM_SETTINGS = re.compile(r"^/api/v1/settings/agent-llm$")
_MODEL_SETTINGS = re.compile(r"^/api/v1/settings/agent-models$")
_REPORTS = re.compile(r"^/api/v1/reports/$")
_REPORT = re.compile(r"^/api/v1/reports/(?P<rid>[0-9a-fA-F-]{36})$")
_NETWORKS_UPLOAD = re.compile(
    r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/networks/upload$"
)
_NETWORKS = re.compile(r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/networks$")
_TOPICS = re.compile(r"^/api/v1/agent/topics$")

_OPEN = frozenset({"queued", "streaming"})
_COOKIE = "pypsa_session={}; Path=/"
_AUTH_COOKIE = re.compile(r"(?:^|;\s*)pypsa_session=([^;]+)")
_DEFAULT_SESSION_NAME = "New session"


@dataclass
class FakeTurn:
    """One scripted assistant turn.

    An ordinary turn is consumed by the next ``send()``. One with ``event``
    set is injected instead as an event row plus a paired assistant row on
    the next session view, the way tests script a resume.
    """

    text: str
    tool_calls: list[str] = field(default_factory=list)
    run_ids: list[UUID] = field(default_factory=list)
    # The `chart` and `chart-ref` parts the turn placed, built with
    # `chart_part` and `chart_ref_part`, and the reports it wrote to
    # (`report-ref` parts).
    charts: list[dict[str, Any]] = field(default_factory=list)
    report_ids: list[str] = field(default_factory=list)
    # Polls of the session view the reply stays `queued` (empty) for before it
    # takes this turn's status and parts.
    queued_polls: int = 0
    status: str = "complete"
    event: str | None = None
    tokens: TokenTotals = field(default_factory=TokenTotals)
    # Overrides `_turn_parts`'s default per-tool-call summary, keyed by tool
    # name. A `submit_bundle` call defaults to a successful summary (most
    # scripted turns want that); set an entry here (e.g. an `{"error": ...}`
    # body) to script a rejected call instead.
    tool_summaries: dict[str, str] = field(default_factory=dict)
    # Replaces the parts built from `text` and `tool_calls`.
    parts: list[dict[str, Any]] | None = None


def chart_part(
    *, title: str = "chart", source: str = "dispatch", project_id: UUID | None = None
) -> dict[str, Any]:
    """A `ChartPart` as main stores it: the inline `ChartDefinition`, a dispatch
    chart by default."""
    return {
        "type": "chart",
        "project_id": str(project_id or UUID(int=0)),
        "definition": {
            "source": source,
            "form": "storage",
            "networks": ["network.nc"],
            "query": {},
        },
        "title": title,
        "directive": f'::chart{{source="{source}"}}',
    }


def chart_ref_part(
    entry_id: str,
    *,
    title: str = "chart",
    scope_kind: str = "network",
    scope_id: str = "network.nc",
    project_id: UUID | None = None,
) -> dict[str, Any]:
    """A `ChartRefPart`: a figure placed on a board, resolved through the board."""
    return {
        "type": "chart-ref",
        "project_id": str(project_id or UUID(int=0)),
        "scope_kind": scope_kind,
        "scope_id": scope_id,
        "entry_id": entry_id,
        "title": title,
        "gist": None,
    }


_FAKE_SUBMIT_BUNDLE_SUCCESS_SUMMARY = (
    '{"run_id": "00000000-0000-0000-0000-000000000000", "name": "bundle-o0", '
    '"status": "QUEUED", "monitor_id": "00000000-0000-0000-0000-000000000000"}'
)


def _tool_summary(turn: FakeTurn, name: str) -> str:
    """The stored summary for one tool call, `turn.tool_summaries`'s override or
    a realistic default. `submit_bundle` defaults to success, since that is
    what nearly every scripted bundle turn means; other tools default to "",
    unread by anything today."""
    if name in turn.tool_summaries:
        return turn.tool_summaries[name]
    if name == "submit_bundle":
        return _FAKE_SUBMIT_BUNDLE_SUCCESS_SUMMARY
    return ""


def _turn_parts(turn: FakeTurn, text: str) -> list[dict[str, Any]]:
    """The stored parts a real turn's accumulator would have built."""
    if turn.parts is not None:
        return list(turn.parts)
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    parts.extend(
        {
            "type": "tool-call",
            "id": str(uuid4()),
            "name": name,
            "args": {},
            "summary": _tool_summary(turn, name),
        }
        for name in turn.tool_calls
    )
    parts.extend(
        {"type": "run-ref", "run_id": str(run_id), "name": "run"}
        for run_id in turn.run_ids
    )
    parts.extend(turn.charts)
    parts.extend(
        {"type": "report-ref", "report_id": report_id, "name": "Project report"}
        for report_id in turn.report_ids
    )
    return parts


def _message_row(
    role: str, turn: FakeTurn, *, text: str | None = None
) -> dict[str, Any]:
    """A stored row for `turn`. `text` overrides `turn.text` for an event row."""
    row_text = turn.text if text is None else text
    return {
        "id": str(uuid4()),
        "role": role,
        "prompt_id": None,
        "status": turn.status,
        "failure": None,
        "parts_seq": "0-0",
        "active": True,
        "parts": {"version": 1, "parts": _turn_parts(turn, row_text)},
        # Naive, no offset - matches the real app's stripped-tzinfo ORM serialization.
        "created_at": "2024-01-01T00:00:00.000000",
        "completed_at": None,
        "input_tokens": turn.tokens.input,
        "output_tokens": turn.tokens.output,
        "cache_read_tokens": turn.tokens.cache_read,
        "cache_write_tokens": turn.tokens.cache_write,
        "rating": None,
        "version_index": None,
        "version_count": None,
    }


class _FrameStream(httpx.AsyncByteStream):
    """An open session stream: yields frames as the fake logs them, forever."""

    def __init__(self, fake: FakeApp, session_id: UUID, cursor: int) -> None:
        self._fake = fake
        self._session_id = session_id
        self._cursor = cursor

    async def __aiter__(self) -> AsyncIterator[bytes]:
        sent = 0
        while True:
            log = self._fake._frames.get(self._session_id, [])
            if self._cursor >= len(log):
                await asyncio.sleep(0.005)
                continue
            if sent and self._session_id in self._fake._fail_stream:
                raise httpx.ReadError("FakeApp: stream dropped")
            frame = log[self._cursor]
            self._cursor += 1
            sent += 1
            yield f"event: {frame['event']}\ndata: {json.dumps(frame)}\n\n".encode()


class FakeApp:
    """In-memory app double. One instance per test, feeds httpx.MockTransport."""

    def __init__(self) -> None:
        self.setup_done = False
        self.calls: list[tuple[str, str]] = []
        self.cookie_headers: list[str | None] = []
        self.last_request_body: bytes = b""
        self.last_request_params: dict[str, str] = {}
        self.projects: set[UUID] = set()
        self.project_records: dict[UUID, dict[str, Any]] = {}
        self.agent_state = "ready"
        self.agent_models: list[str] = ["gpt-test"]
        self.app_version: str | None = None
        self.currency = "EUR"
        # Per session or run: the `cost` block its body carries.
        self.session_costs: dict[UUID, dict[str, Any]] = {}
        self.run_costs: dict[UUID, dict[str, Any]] = {}
        # Popped per version read: a str or None is served, an int is a failure status.
        self.version_queue: list[str | int | None] = []
        # When set, every session reports this model whatever was asked.
        self.session_model: str | None = None
        self.workflow_requested: set[UUID] = set()
        self.workflow_polls_needed: dict[UUID, int] = {}
        self._workflow_polls_seen: dict[UUID, int] = {}
        self.sessions: set[UUID] = set()
        self.session_records: dict[UUID, dict[str, Any]] = {}
        # Whether the account may list every user's sessions (else a 403).
        self.admin = True
        # Sessions owned by another user: in the admin list only, the
        # account's own routes answer 404 for them.
        self.foreign_sessions: dict[UUID, dict[str, Any]] = {}
        self.admin_status_override: int | None = None
        # When set, every delete answers this status and removes nothing.
        self.delete_status: int | None = None
        self._queued_session_ids: list[UUID] = []
        self.messages: dict[UUID, list[dict[str, Any]]] = {}
        self.unreachable = False
        # When on, every route but setup, login and version answers 401 unless
        # the request carries the current session cookie.
        self.require_auth = False
        self.session_id = "fake-session-id"
        self.scripts: dict[UUID, list[FakeTurn]] = {}
        self._pending_resumes: dict[UUID, list[FakeTurn]] = {}
        # A reply held queued: message id to (view polls left, its final row).
        self._held: dict[str, tuple[int, dict[str, Any]]] = {}
        self._hang_next: set[UUID] = set()
        self.hung_messages: set[UUID] = set()
        # A session's open `StudyView` (stage, specs, bundle, review ...);
        # absent means no study yet.
        self.studies: dict[UUID, dict[str, Any]] = {}
        # The session log: every `WireFrame` a post produced, in order. A
        # stream starts after the frames present when it opened.
        self._frames: dict[UUID, list[dict[str, Any]]] = {}
        # Frames of other messages slipped in around the next turn's own.
        self._noise: dict[UUID, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
        self._fail_stream: set[UUID] = set()
        self.runs: dict[UUID, str] = {}
        # A run's config snapshot; a bundle run keeps none, so absent is a 404.
        self.run_configs: dict[UUID, str] = {}
        # Phase-0 additions: the routes a persona driver and the evidence
        # writer use beyond the turn protocol.
        self.llm_settings: dict[str, Any] = {}
        self.model_patches: list[dict[str, Any]] = []
        self.reports: dict[UUID, dict[str, Any]] = {}
        # Boards by (scope kind, scope id): their `BoardFigure` rows.
        self.boards: dict[tuple[str, str], list[dict[str, Any]]] = {}
        # `TopicTile` rows `GET agent/topics` serves.
        self.topics: list[dict[str, Any]] = []
        self.uploads: list[tuple[UUID, str, int]] = []
        # Each project's `NetworkEntry` rows, by file stem.
        self.networks: dict[UUID, dict[str, dict[str, Any]]] = {}
        # Listings an upload stays `converting` for before it is `ready`.
        self.network_polls_needed: int = 0
        self._network_polls_seen: dict[tuple[UUID, str], int] = {}
        # File stem to the error its conversion fails with.
        self.failing_networks: dict[str, str] = {}
        # Uploads refused with the task backend's boot-time 503 before one
        # is accepted, as a just-launched app does.
        self.uploads_starting = 0

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def queue_session_id(self, session_id: UUID) -> None:
        """Make the next `create_session()` return this id instead of a random one.

        Lets a test know the session id before it exists, so it can script
        turns for it ahead of the call that creates it.
        """
        self._queued_session_ids.append(session_id)

    def script(self, session_id: UUID, turns: list[FakeTurn]) -> None:
        """Queue turns: an ordinary one for the next `send()`, an event one
        (``event`` set) for the next messages listing, how tests script a
        resume."""
        for turn in turns:
            if turn.event is None:
                self.scripts.setdefault(session_id, []).append(turn)
            else:
                self._pending_resumes.setdefault(session_id, []).append(turn)

    def release_resume(self, session_id: UUID, turn: FakeTurn) -> None:
        """Materialize one resume (event row plus assistant row) immediately,
        bypassing `script()`'s queue timing, so a test can drive resumes at
        exact moments instead of racing a client poll.
        """
        assert turn.event is not None, "only an event-turn belongs here"
        rows = self.messages.setdefault(session_id, [])
        rows.append(_message_row("event", turn, text=turn.event))
        rows.append(_message_row("assistant", turn))

    def delay_workflow(self, project_id: UUID, polls: int) -> None:
        """Make the workflow report ready only from the (polls+1)th GET on."""
        self.workflow_polls_needed[project_id] = polls

    def hang_next_events(self, session_id: UUID) -> None:
        """Make the next `send()` in this session stay `streaming` forever."""
        self._hang_next.add(session_id)

    def fail_mid_stream(self, session_id: UUID) -> None:
        """Make the session stream drop its connection after its first frame."""
        self._fail_stream.add(session_id)

    def frame_noise(
        self,
        session_id: UUID,
        *,
        before: list[dict[str, Any]] | None = None,
        after: list[dict[str, Any]] | None = None,
    ) -> None:
        """Put frames around the next turn's own in the session log, the way
        another message's frames share the one session stream."""
        self._noise[session_id] = (before or [], after or [])

    def set_run_status(self, run_id: UUID, status: str) -> None:
        """Make `run_id`'s run detail endpoint report `status`."""
        self.runs[run_id] = status

    def set_session_cost(
        self, session_id: UUID, amount: int, unpriced: list[str] | None = None
    ) -> None:
        """Make the session view carry a `cost` block of `amount` micro-units."""
        self.session_costs[session_id] = self._cost_block(amount, unpriced)

    def set_run_cost(
        self, run_id: UUID, amount: int, unpriced: list[str] | None = None
    ) -> None:
        """Make the run status carry a `cost` block of `amount` micro-units."""
        self.run_costs[run_id] = self._cost_block(amount, unpriced)

    def _cost_block(self, amount: int, unpriced: list[str] | None) -> dict[str, Any]:
        return {
            "amount": amount,
            "currency": self.currency,
            "unpriced": unpriced or [],
        }

    async def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path
        self.calls.append((method, path))
        self.cookie_headers.append(request.headers.get("cookie"))
        self.last_request_body = request.content
        self.last_request_params = dict(request.url.params)

        if self.unreachable:
            raise httpx.ConnectError("FakeApp: unreachable", request=request)

        public = _SETUP.match(path) or _LOGIN.match(path) or _VERSION.match(path)
        if self.require_auth and not public and not self._authenticated(request):
            return httpx.Response(401, json={"detail": "Authentication required"})

        if method == "POST" and _SETUP.match(path):
            return self._setup()
        if method == "POST" and _LOGIN.match(path):
            return self._login()
        if method == "GET" and _VERSION.match(path):
            return self._version()
        if _PROJECTS.match(path):
            if method == "POST":
                return self._create_project(request)
            if method == "GET":
                return self._list_projects()
        if match := _WORKFLOW.match(path):
            project_id = UUID(match.group("pid"))
            if method == "POST":
                return self._create_workflow(project_id, request)
            if method == "GET":
                return self._get_workflow(project_id)
        if method == "DELETE" and (match := _PROJECT.match(path)):
            return self._delete_project(UUID(match.group("pid")))
        if method == "DELETE" and (match := _ADMIN_SESSION.match(path)):
            return self._delete_session(UUID(match.group("sid")))
        if method == "GET" and _ADMIN_SESSIONS.match(path):
            return self._admin_sessions(request)
        if _SESSIONS.match(path):
            if method == "POST":
                return self._create_session(request)
            if method == "GET":
                return self._list_sessions()
        if method == "POST" and (match := _MESSAGES.match(path)):
            return self._post_message(UUID(match.group("sid")), request)
        if method == "POST" and (match := _FORK.match(path)):
            return self._fork_session(UUID(match.group("sid")))
        if method == "GET" and (match := _STREAM.match(path)):
            return self._stream(UUID(match.group("sid")))
        if method == "GET" and (match := _STUDY.match(path)):
            study = self.studies.get(UUID(match.group("sid")))
            return httpx.Response(200, json={"study": study})
        if method == "GET" and (match := _BOARD.match(path)):
            return self._board(match.group("kind"), request)
        if match := _RUN.match(path):
            return self._run_status(UUID(match.group("rid")))
        if match := _RUN_CONFIG.match(path):
            config = self.run_configs.get(UUID(match.group("rid")))
            if config is None:
                return httpx.Response(404, json={"detail": "No config snapshot"})
            return httpx.Response(200, text=config)
        if method == "GET" and (match := _SESSION.match(path)):
            return self._get_session(UUID(match.group("sid")))
        if method == "GET" and _TOPICS.match(path):
            return httpx.Response(200, json=self.topics)
        if method == "PUT" and _LLM_SETTINGS.match(path):
            return self._put_llm_settings(request)
        if method == "PATCH" and _MODEL_SETTINGS.match(path):
            return self._patch_model(request)
        if _REPORTS.match(path):
            if method == "POST":
                return self._create_report(request)
            if method == "GET":
                return httpx.Response(200, json=list(self.reports.values()))
        if match := _REPORT.match(path):
            if method == "PUT":
                return self._update_report(UUID(match.group("rid")), request)
            return self._get_report(UUID(match.group("rid")))
        if method == "POST" and (match := _NETWORKS_UPLOAD.match(path)):
            return self._upload_network(UUID(match.group("pid")), request)
        if method == "GET" and (match := _NETWORKS.match(path)):
            return self._list_networks(UUID(match.group("pid")))

        msg = f"FakeApp: unhandled request {method} {path}"
        raise AssertionError(msg)

    def expire_session(self) -> None:
        """Invalidate the current session: no cookie issued so far matches."""
        self.session_id = f"expired-{uuid4()}"

    def _authenticated(self, request: httpx.Request) -> bool:
        match = _AUTH_COOKIE.search(request.headers.get("cookie") or "")
        return match is not None and match.group(1) == self.session_id

    def _new_session_cookie(self) -> dict[str, str]:
        self.session_id = str(uuid4())
        return {"set-cookie": _COOKIE.format(self.session_id)}

    def _setup(self) -> httpx.Response:
        if self.setup_done:
            detail = {"detail": "Setup has already been completed"}
            return httpx.Response(409, json=detail)
        self.setup_done = True
        return httpx.Response(
            201, json={"id": str(uuid4())}, headers=self._new_session_cookie()
        )

    def _login(self) -> httpx.Response:
        return httpx.Response(
            200, json={"id": str(uuid4())}, headers=self._new_session_cookie()
        )

    def _delete_project(self, project_id: UUID) -> httpx.Response:
        if self.delete_status is not None:
            return httpx.Response(self.delete_status, json={"detail": "no"})
        if project_id not in self.projects:
            return httpx.Response(404, json={"detail": "Project not found"})
        self.projects.discard(project_id)
        self.project_records.pop(project_id, None)
        return httpx.Response(204)

    def _delete_session(self, session_id: UUID) -> httpx.Response:
        if self.delete_status is not None:
            return httpx.Response(self.delete_status, json={"detail": "no"})
        if not self.admin:
            return httpx.Response(403, json={"detail": "Admin access required"})
        if session_id not in self.sessions:
            return httpx.Response(404, json={"detail": "Session not found"})
        self.sessions.discard(session_id)
        self.session_records.pop(session_id, None)
        return httpx.Response(204)

    def _create_project(self, request: httpx.Request) -> httpx.Response:
        project_id = uuid4()
        self.projects.add(project_id)
        body = json.loads(request.content)
        self.project_records[project_id] = {
            "id": str(project_id),
            "name": body.get("name"),
        }
        return httpx.Response(201, json={"id": str(project_id)})

    def _list_projects(self) -> httpx.Response:
        rows = list(self.project_records.values())
        return httpx.Response(200, json={"data": rows, "meta": {"total": len(rows)}})

    def _version(self) -> httpx.Response:
        version = self.app_version
        if self.version_queue:
            queued = self.version_queue.pop(0)
            if isinstance(queued, int):
                return httpx.Response(queued, json={"detail": "version failed"})
            version = queued
        return httpx.Response(
            200,
            json={
                "agent": self.agent_state,
                "agent_models": self.agent_models,
                "currency": self.currency,
                **({"version": version} if version else {}),
            },
        )

    def _create_workflow(
        self, project_id: UUID, request: httpx.Request
    ) -> httpx.Response:
        if project_id in self.workflow_requested:
            detail = {"detail": "project already has a workflow"}
            return httpx.Response(409, json=detail)
        self.workflow_requested.add(project_id)
        return httpx.Response(
            202,
            json={
                "task_id": "fake-task",
                "status_url": "/api/v1/tasks/fake-task",
                "message": "Task queued. Poll status_url for results.",
            },
        )

    def _get_workflow(self, project_id: UUID) -> httpx.Response:
        seen = self._workflow_polls_seen.get(project_id, 0)
        needed = self.workflow_polls_needed.get(project_id, 0)
        status = "ready" if seen >= needed else "absent"
        self._workflow_polls_seen[project_id] = seen + 1
        return httpx.Response(
            200,
            json={
                "status": status,
                "error": None,
                "workflow_url": "https://example.invalid/workflow.git",
                "workflow_sha": "deadbeef" if status == "ready" else None,
                "branch": None,
            },
        )

    def _create_session(self, request: httpx.Request) -> httpx.Response:
        session_id = (
            self._queued_session_ids.pop(0) if self._queued_session_ids else uuid4()
        )
        self.sessions.add(session_id)
        self.messages[session_id] = []
        body = json.loads(request.content)
        # Naive, no offset - the real app's ORM strips tzinfo before
        # serializing, e.g. AgentSessionResponse's created_at/updated_at.
        created_at = "2024-01-01T00:00:00.000000"
        record = {
            "id": str(session_id),
            "name": body.get("name", _DEFAULT_SESSION_NAME),
            "model": self.session_model or body.get("model"),
            "skills": [],
            "project_id": body.get("project_id"),
            "created_at": created_at,
            "updated_at": created_at,
        }
        self.session_records[session_id] = record
        return httpx.Response(201, json=self._view(session_id))

    def _fork_session(self, session_id: UUID) -> httpx.Response:
        source = self.session_records.get(session_id)
        if source is None:
            return httpx.Response(404, json={"detail": "Session not found"})
        if self._live_message_id(session_id) is not None:
            return httpx.Response(409, json={"detail": "A turn is already in progress"})
        project_id = uuid4()
        self.projects.add(project_id)
        project = {"id": str(project_id), "name": f"{source['name']} (fork)"}
        self.project_records[project_id] = project
        new_id = (
            self._queued_session_ids.pop(0) if self._queued_session_ids else uuid4()
        )
        self.sessions.add(new_id)
        self.messages[new_id] = []
        self.session_records[new_id] = {
            **source,
            "id": str(new_id),
            "project_id": str(project_id),
        }
        return httpx.Response(
            201,
            json={
                "session": self._view(new_id),
                "project": project,
                "message_id": None,
            },
        )

    def _list_sessions(self) -> httpx.Response:
        keys = ("id", "name", "project_id", "model", "updated_at")
        rows = [
            {key: record[key] for key in keys}
            for record in self.session_records.values()
        ]
        return httpx.Response(200, json=rows)

    def add_foreign_session(
        self, name: str = "someone else's", project_id: UUID | None = None
    ) -> UUID:
        """A session another user owns, visible only through the admin list."""
        session_id = uuid4()
        self.foreign_sessions[session_id] = {
            "id": str(session_id),
            "name": name,
            "model": "gpt-test",
            "project_id": str(project_id or uuid4()),
            "updated_at": "2024-02-01T00:00:00.000000",
            "created_at": "2024-02-01T00:00:00.000000",
            "user_id": str(uuid4()),
        }
        return session_id

    def _admin_sessions(self, request: httpx.Request) -> httpx.Response:
        """The real route's `{data, meta}` page over every user's sessions."""
        if self.admin_status_override is not None:
            return httpx.Response(self.admin_status_override, json={"detail": "no"})
        if not self.admin:
            return httpx.Response(403, json={"detail": "Admin access required"})
        rows = [
            {
                **{k: v for k, v in record.items() if k != "skills"},
                "user_id": str(uuid4()),
            }
            for record in self.session_records.values()
        ] + list(self.foreign_sessions.values())
        offset = int(request.url.params.get("offset", 0))
        limit = int(request.url.params.get("limit", 100))
        page = rows[offset : offset + limit]
        return httpx.Response(
            200,
            json={
                "data": page,
                "meta": {
                    "total": len(rows),
                    "offset": offset,
                    "limit": limit,
                    "count": len(page),
                },
            },
        )

    def _post_message(self, session_id: UUID, request: httpx.Request) -> httpx.Response:
        if self._live_message_id(session_id) is not None:
            # The real app's partial unique index: one open row per session.
            return httpx.Response(409, json={"detail": "A turn is already in progress"})
        body = json.loads(request.content)
        user_turn = FakeTurn(text=str(body["content"]))
        self.messages.setdefault(session_id, []).append(_message_row("user", user_turn))

        if session_id in self._hang_next:
            self._hang_next.discard(session_id)
            hung = _message_row("assistant", FakeTurn(text="", status="streaming"))
            hung["parts"] = {"version": 1, "parts": []}
            self.hung_messages.add(UUID(hung["id"]))
            self.messages[session_id].append(hung)
            self._log_turn(session_id, hung, hung)
            return httpx.Response(200, json={"message_id": hung["id"]})

        queue = self.scripts.get(session_id, [])
        if not queue:
            msg = f"FakeApp: no scripted turn left for session {session_id}"
            raise AssertionError(msg)
        turn = queue.pop(0)
        row = _message_row("assistant", turn)
        self._log_turn(session_id, row, dict(row))
        if turn.queued_polls > 0:
            self._held[row["id"]] = (turn.queued_polls, dict(row))
            row["status"] = "queued"
            row["parts"] = {"version": 1, "parts": []}
        self.messages[session_id].append(row)
        return httpx.Response(200, json={"message_id": row["id"]})

    def _log_turn(
        self, session_id: UUID, row: dict[str, Any], final: dict[str, Any]
    ) -> None:
        """Append the frames of the turn of assistant row `row`."""
        message_id = row["id"]
        before, after = self._noise.pop(session_id, ([], []))
        log = self._frames.setdefault(session_id, [])
        log.extend(before)
        log.append({"event": "message", "message": {**row, "status": "queued"}})
        log.append({"event": "message", "message": {**row, "status": "streaming"}})
        if final is not row or row["status"] != "streaming":
            for index, part in enumerate(final["parts"]["parts"]):
                if part["type"] == "text":
                    log.append(
                        {
                            "event": "text-delta",
                            "message_id": message_id,
                            "delta": part["text"],
                        }
                    )
                    continue
                log.append(
                    {
                        "event": "part",
                        "message_id": message_id,
                        "index": index,
                        "part": part,
                    }
                )
                if part["type"] == "tool-call":
                    log.append(
                        {
                            "event": "tool-result",
                            "message_id": message_id,
                            "id": part["id"],
                            "summary": part["summary"],
                            "touched": [],
                        }
                    )
            log.append({"event": "message", "message": final})
        log.extend(after)

    def _stream(self, session_id: UUID) -> httpx.Response:
        """The session stream, from the frames logged by now onwards."""
        if session_id not in self.session_records:
            return httpx.Response(404, json={"detail": "Session not found"})
        cursor = len(self._frames.get(session_id, []))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_FrameStream(self, session_id, cursor),
        )

    def _release_resumes(self, session_id: UUID) -> None:
        """Materialize any resume scripted since the last view."""
        for turn in self._pending_resumes.pop(session_id, []):
            assert turn.event is not None, "only an event-turn belongs here"
            rows = self.messages.setdefault(session_id, [])
            rows.append(_message_row("event", turn, text=turn.event))
            rows.append(_message_row("assistant", turn))

    def _age_held(self, session_id: UUID) -> None:
        """One view poll passed: a held reply moves on once its polls are used."""
        for row in self.messages.get(session_id, []):
            held = self._held.get(row["id"])
            if held is None:
                continue
            left, final = held
            if left > 1:
                self._held[row["id"]] = (left - 1, final)
                continue
            del self._held[row["id"]]
            row.update(final)

    def _run_status(self, run_id: UUID) -> httpx.Response:
        status = self.runs.get(run_id)
        if status is None:
            return httpx.Response(404, json={"detail": "Run not found"})
        cost = self.run_costs.get(run_id) or self._cost_block(0, None)
        return httpx.Response(
            200, json={"id": str(run_id), "status": status, "cost": cost}
        )

    def _live_message_id(self, session_id: UUID) -> str | None:
        for row in self.messages.get(session_id, []):
            if row["role"] == "assistant" and row["status"] in _OPEN:
                return str(row["id"])
        return None

    def settle_hung(self, session_id: UUID, turn: FakeTurn) -> None:
        """Finish a hung streaming row with `turn`'s content, the way a real
        turn ends after the client gave up on its stream."""
        for row in self.messages.get(session_id, []):
            if row["role"] == "assistant" and row["status"] in _OPEN:
                row["status"] = turn.status
                row["parts"] = {"version": 1, "parts": _turn_parts(turn, turn.text)}
                self.hung_messages.discard(UUID(row["id"]))
                return

    def _view(self, session_id: UUID) -> dict[str, Any]:
        """The `AgentSessionView` body: the session fields, monitors, the active
        messages and the log head."""
        return {
            **self.session_records[session_id],
            "monitors": [],
            "messages": [dict(row) for row in self.messages.get(session_id, [])],
            "seq": "0-0",
            "cost": self.session_costs.get(session_id) or self._cost_block(0, None),
        }

    def _get_session(self, session_id: UUID) -> httpx.Response:
        if session_id not in self.session_records:
            return httpx.Response(404, json={"detail": "Session not found"})
        self._release_resumes(session_id)
        view = self._view(session_id)
        self._age_held(session_id)
        return httpx.Response(200, json=view)

    def _put_llm_settings(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.llm_settings = body
        # A connection change drops every curated model, like the real app.
        self.agent_models = []
        return httpx.Response(
            200,
            json={
                "base_url": body.get("base_url"),
                "has_api_key": bool(body.get("api_key")),
                "configured": True,
            },
        )

    def _patch_model(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.model_patches.append(body)
        model = str(body["id"])
        if body.get("enabled") and model not in self.agent_models:
            self.agent_models.append(model)
        if body.get("default") and model in self.agent_models:
            self.agent_models.remove(model)
            self.agent_models.insert(0, model)
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "id": m,
                        "context_length": None,
                        "enabled": True,
                        "default": i == 0,
                        "available": True,
                    }
                    for i, m in enumerate(self.agent_models)
                ],
                "error": None,
            },
        )

    def _create_report(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        report_id = uuid4()
        record = {
            "id": str(report_id),
            "name": body["name"],
            "project_id": body["project_id"],
            "markdown": body.get("markdown", ""),
            "effective_role": "owner",
            "created_at": "2024-01-01T00:00:00.000000",
            "updated_at": "2024-01-01T00:00:00.000000",
        }
        self.reports[report_id] = record
        return httpx.Response(201, json=record)

    def _update_report(self, report_id: UUID, request: httpx.Request) -> httpx.Response:
        record = self.reports.get(report_id)
        if record is None:
            return httpx.Response(404, json={"detail": "Report not found"})
        body = json.loads(request.content)
        if body.get("updated_at") != record["updated_at"]:
            return httpx.Response(
                409, json={"detail": "Report changed since you loaded it"}
            )
        if body.get("name") is not None:
            record["name"] = body["name"]
        if body.get("markdown") is not None:
            record["markdown"] = body["markdown"]
        record["updated_at"] = "2024-01-02T00:00:00.000000"
        return httpx.Response(200, json=record)

    def _get_report(self, report_id: UUID) -> httpx.Response:
        record = self.reports.get(report_id)
        if record is None:
            return httpx.Response(404, json={"detail": "Report not found"})
        return httpx.Response(200, json=record)

    def set_board(
        self, scope_kind: str, scope_id: str, figures: list[tuple[str, str, str]]
    ) -> None:
        """Place (entry id, chart source, title) figures on a board."""
        self.boards[(scope_kind, scope_id)] = [
            {
                "entry_id": entry_id,
                "slug": None,
                "definition": {"source": source, "networks": [scope_id], "query": {}},
                "title": title,
                "gist": None,
                "origin": "asked",
            }
            for entry_id, source, title in figures
        ]

    def _board(self, scope_kind: str, request: httpx.Request) -> httpx.Response:
        scope_id = request.url.params.get("scope_id", "")
        return httpx.Response(
            200,
            json={
                "scope_kind": scope_kind,
                "scope_id": scope_id,
                "name": scope_id,
                "version": "1",
                "figures": self.boards.get((scope_kind, scope_id), []),
                "hidden": [],
                "skipped": [],
            },
        )

    @staticmethod
    def _network_entry(name: str, state: str, error: str | None) -> dict[str, Any]:
        """A `NetworkEntry`: a listing row of a project's networks."""
        ready = state == "ready"
        return {
            "path": f"{name}.nc" if ready else f"uploads/{name}.nc",
            "state": state,
            "name": name,
            "error": error,
            "run_id": None,
            "source_path": None,
            "version": "1" if ready else None,
            "origin": "upload",
        }

    def _upload_network(
        self, project_id: UUID, request: httpx.Request
    ) -> httpx.Response:
        if self.uploads_starting > 0:
            self.uploads_starting -= 1
            return httpx.Response(
                503, json={"detail": "Task backend is starting up, retry shortly"}
            )
        content_type = request.headers.get("content-type", "")
        assert content_type.startswith("multipart/form-data"), content_type
        body = request.content
        file_match = re.search(rb'name="file"; filename="([^"]+)"', body)
        assert file_match is not None, body[:200]
        filename = file_match.group(1).decode()
        name = PurePosixPath(filename).stem
        self.uploads.append((project_id, filename, len(body)))
        self._network_polls_seen[(project_id, name)] = 0
        entry = self._network_entry(name, "converting", None)
        self.networks.setdefault(project_id, {})[name] = entry
        return httpx.Response(202, json=entry)

    def _list_networks(self, project_id: UUID) -> httpx.Response:
        rows: list[dict[str, Any]] = []
        for name in self.networks.get(project_id, {}):
            seen = self._network_polls_seen[(project_id, name)]
            self._network_polls_seen[(project_id, name)] = seen + 1
            if name in self.failing_networks:
                rows.append(
                    self._network_entry(name, "failed", self.failing_networks[name])
                )
            elif seen >= self.network_polls_needed:
                rows.append(self._network_entry(name, "ready", None))
            else:
                rows.append(self._network_entry(name, "converting", None))
        return httpx.Response(200, json={"data": rows})
