"""In-memory stand-in for pypsa-app's session/turn/SSE protocol.

Plugs into httpx.MockTransport via ``FakeApp().transport``.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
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
_EVENTS = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/events$")
_ARTIFACT_CHECK = re.compile(
    r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/artifacts/check$"
)
_ARTIFACT = re.compile(
    r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/artifacts/(?P<name>.+)$"
)
_FIGURE = re.compile(
    r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/figures/(?P<fid>.+)$"
)
_RUN = re.compile(r"^/api/v1/runs/(?P<rid>[0-9a-fA-F-]{36})$")
_RUN_CONFIG = re.compile(r"^/api/v1/runs/(?P<rid>[0-9a-fA-F-]{36})/config$")
_ADMIN_SESSIONS = re.compile(r"^/api/v1/admin/sessions$")
_SESSION = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})$")
_CALL = re.compile(
    r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/calls/(?P<cid>[^/]+)$"
)
_TOOLS = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/tools$")
_SUBAGENTS = re.compile(r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/subagents$")
_KNOWLEDGE = re.compile(
    r"^/api/v1/agent/sessions/(?P<sid>[0-9a-fA-F-]{36})/knowledge/(?P<path>.+)$"
)
_LLM_SETTINGS = re.compile(r"^/api/v1/settings/agent-llm$")
_MODEL_SETTINGS = re.compile(r"^/api/v1/settings/agent-models$")
_REPORTS = re.compile(r"^/api/v1/reports/$")
_REPORT = re.compile(r"^/api/v1/reports/(?P<rid>[0-9a-fA-F-]{36})$")
_PROJECT_REPORT = re.compile(r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/report$")
_PROJECT_FIGURES = re.compile(r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/figures$")
_PROJECT_FIGURE_FILE = re.compile(
    r"^/api/v1/projects/(?P<pid>[0-9a-fA-F-]{36})/figures/(?P<fid>[^/]+)/"
    r"(?P<file>figure\.json|meta\.json)$"
)
_NETWORKS = re.compile(r"^/api/v1/networks/$")
_TASK_STATUS = re.compile(r"^/api/v1/tasks/status/(?P<tid>[^/]+)$")

_COOKIE = "pypsa_session=fake-session-id; Path=/"
_DEFAULT_SESSION_NAME = "New session"
_DEFAULT_FIGURE_CONTENT_TYPE = "image/png"


@dataclass
class FakeTurn:
    """One scripted assistant turn.

    An ordinary turn is consumed by the next ``send()``. One with ``event``
    set is injected instead as an event row plus a paired assistant row on
    the next messages listing, the way tests script a resume.
    """

    text: str
    tool_calls: list[str] = field(default_factory=list)
    run_ids: list[UUID] = field(default_factory=list)
    figure_ids: list[str] = field(default_factory=list)
    # Project figure bundles the turn drew (`custom-figure` parts) and the
    # reports it wrote to (`report-ref` parts).
    custom_figure_ids: list[str] = field(default_factory=list)
    report_ids: list[str] = field(default_factory=list)
    status: str = "complete"
    event: str | None = None
    tokens: TokenTotals = field(default_factory=TokenTotals)
    # Overrides `_turn_parts`'s default per-tool-call summary, keyed by tool
    # name. A `submit_bundle` call defaults to a successful summary (most
    # scripted turns want that); set an entry here (e.g. an `{"error": ...}`
    # body) to script a rejected call instead.
    tool_summaries: dict[str, str] = field(default_factory=dict)


@dataclass
class FakeCheck:
    """One scripted artifacts/check verdict. Findings are (level, code, msg)."""

    passed: bool
    specs_findings: list[tuple[str, str, str]] = field(default_factory=list)
    run_prefixes: list[str] = field(default_factory=list)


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
    parts.extend(
        {
            "type": "figure",
            "figure_id": figure_id,
            "name": "figure",
            "caption": "",
            "media_type": "image/png",
            "interactive_id": "",
        }
        for figure_id in turn.figure_ids
    )
    parts.extend(
        {
            "type": "custom-figure",
            "figure_id": figure_id,
            "project_id": str(UUID(int=0)),
            "title": "chart",
            "directive": f'::figure{{id="{figure_id}"}}',
        }
        for figure_id in turn.custom_figure_ids
    )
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
        "status": turn.status,
        "parts": {"version": 1, "parts": _turn_parts(turn, row_text)},
        # Naive, no offset - matches the real app's stripped-tzinfo ORM serialization.
        "created_at": "2024-01-01T00:00:00.000000",
        "input_tokens": turn.tokens.input,
        "output_tokens": turn.tokens.output,
        "cache_read_tokens": turn.tokens.cache_read,
        "cache_write_tokens": turn.tokens.cache_write,
    }


def _sse_frames(turn: FakeTurn) -> list[tuple[str, dict[str, Any]]]:
    """The wire frames a real turn streams: text, tool calls, usage, done, card."""
    frames: list[tuple[str, dict[str, Any]]] = [("text-delta", {"delta": turn.text})]
    frames.extend(
        ("tool-call", {"id": str(uuid4()), "name": name, "args": {}})
        for name in turn.tool_calls
    )
    frames.append(
        (
            "usage",
            {
                "input_tokens": turn.tokens.input,
                "output_tokens": turn.tokens.output,
                "cache_read_tokens": turn.tokens.cache_read,
                "cache_write_tokens": turn.tokens.cache_write,
            },
        )
    )
    frames.append(("done", {}))
    frames.append(("change-card", {"files": [], "from_tree": "a", "to_tree": "b"}))
    return frames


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
        self._queued_session_ids: list[UUID] = []
        self.messages: dict[UUID, list[dict[str, Any]]] = {}
        self.unreachable = False
        self._mid_stream_failures: set[UUID] = set()
        self._mid_stream_failure_messages: set[UUID] = set()
        self.scripts: dict[UUID, list[FakeTurn]] = {}
        self._pending_resumes: dict[UUID, list[FakeTurn]] = {}
        self._frames: dict[UUID, list[tuple[str, dict[str, Any]]]] = {}
        self._hang_next: set[UUID] = set()
        self.hung_messages: set[UUID] = set()
        self.artifacts: dict[tuple[UUID, str], str] = {}
        self.checks: dict[str, FakeCheck] = {}
        self.check_errors: dict[str, tuple[int, str]] = {}
        self.runs: dict[UUID, str] = {}
        # A run's config snapshot; a bundle run keeps none, so absent is a 404.
        self.run_configs: dict[UUID, str] = {}
        self.figures: dict[tuple[UUID, str], bytes] = {}
        # Phase-0 additions: the routes a persona driver and the evidence
        # writer use beyond the turn protocol.
        self.llm_settings: dict[str, Any] = {}
        self.model_patches: list[dict[str, Any]] = []
        self.reports: dict[UUID, dict[str, Any]] = {}
        # Each project's Project report id, made on its first read with
        # `new_project_report_markdown` as its content.
        self.project_reports: dict[UUID, UUID] = {}
        self.new_project_report_markdown = ""
        self.project_figures: dict[tuple[UUID, str], dict[str, Any]] = {}
        self.calls_detail: dict[str, dict[str, Any]] = {}
        self.tools: list[dict[str, Any]] = []
        self.subagents: list[dict[str, Any]] = []
        self.knowledge: dict[str, dict[str, Any]] = {}
        self.uploads: list[tuple[UUID, str, int]] = []
        self.task_polls_needed: int = 0
        self._task_polls_seen: dict[str, int] = {}
        self.failing_tasks: set[str] = set()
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
        """Make the next `send()` in this session stream forever."""
        self._hang_next.add(session_id)

    def fail_mid_stream(self, session_id: UUID) -> None:
        """Make the next `send()` in this session stream one frame, then break
        the connection - simulating an app restart mid-turn."""
        self._mid_stream_failures.add(session_id)

    def set_run_status(self, run_id: UUID, status: str) -> None:
        """Make `run_id`'s run detail endpoint report `status`."""
        self.runs[run_id] = status

    async def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path
        self.calls.append((method, path))
        self.cookie_headers.append(request.headers.get("cookie"))
        self.last_request_body = request.content
        self.last_request_params = dict(request.url.params)

        if self.unreachable:
            raise httpx.ConnectError("FakeApp: unreachable", request=request)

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
        if method == "GET" and _ADMIN_SESSIONS.match(path):
            return self._admin_sessions(request)
        if _SESSIONS.match(path):
            if method == "POST":
                return self._create_session(request)
            if method == "GET":
                return self._list_sessions()
        if match := _MESSAGES.match(path):
            session_id = UUID(match.group("sid"))
            if method == "POST":
                return self._post_message(session_id, request)
            if method == "GET":
                return self._list_messages(session_id)
        if match := _FORK.match(path):
            if method == "POST":
                return self._fork_session(UUID(match.group("sid")))
        if match := _EVENTS.match(path):
            session_id = UUID(match.group("sid"))
            message_id = UUID(request.url.params["message"])
            return self._events(session_id, message_id)
        if match := _ARTIFACT_CHECK.match(path):
            session_id = UUID(match.group("sid"))
            stage = request.url.params.get("stage", "scoping")
            return self._check(session_id, stage)
        if match := _ARTIFACT.match(path):
            return self._artifact(UUID(match.group("sid")), match.group("name"))
        if match := _FIGURE.match(path):
            return self._figure(UUID(match.group("sid")), match.group("fid"))
        if match := _RUN.match(path):
            return self._run_status(UUID(match.group("rid")))
        if match := _RUN_CONFIG.match(path):
            config = self.run_configs.get(UUID(match.group("rid")))
            if config is None:
                return httpx.Response(404, json={"detail": "No config snapshot"})
            return httpx.Response(200, text=config)
        if match := _SESSION.match(path):
            return self._get_session(UUID(match.group("sid")))
        if match := _CALL.match(path):
            return self._call(match.group("cid"))
        if _TOOLS.match(path):
            return httpx.Response(200, json=self.tools)
        if _SUBAGENTS.match(path):
            return httpx.Response(200, json=self.subagents)
        if match := _KNOWLEDGE.match(path):
            doc = self.knowledge.get(match.group("path"))
            if doc is None:
                return httpx.Response(404, json={"detail": "unknown document"})
            return httpx.Response(200, json=doc)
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
        if method == "GET" and (match := _PROJECT_REPORT.match(path)):
            return self._get_project_report(UUID(match.group("pid")))
        if match := _PROJECT_FIGURES.match(path):
            return self._list_project_figures(UUID(match.group("pid")))
        if match := _PROJECT_FIGURE_FILE.match(path):
            return self._project_figure_file(
                UUID(match.group("pid")), match.group("fid"), match.group("file")
            )
        if method == "POST" and _NETWORKS.match(path):
            return self._upload_network(request)
        if match := _TASK_STATUS.match(path):
            return self._task_status(match.group("tid"))

        msg = f"FakeApp: unhandled request {method} {path}"
        raise AssertionError(msg)

    def _setup(self) -> httpx.Response:
        if self.setup_done:
            detail = {"detail": "Setup has already been completed"}
            return httpx.Response(409, json=detail)
        self.setup_done = True
        return httpx.Response(
            201, json={"id": str(uuid4())}, headers={"set-cookie": _COOKIE}
        )

    def _login(self) -> httpx.Response:
        return httpx.Response(
            200, json={"id": str(uuid4())}, headers={"set-cookie": _COOKIE}
        )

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
        return httpx.Response(
            200,
            json={
                "agent": self.agent_state,
                "agent_models": self.agent_models,
                **({"version": self.app_version} if self.app_version else {}),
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
            "project_id": body.get("project_id"),
            "instructions": body.get("instructions"),
            # The app still accepts the field; the harness never sends it.
            "study_type": body.get("study_type"),
            "created_at": created_at,
            "updated_at": created_at,
            "monitors": [],
            "live_message_id": None,
        }
        self.session_records[session_id] = record
        return httpx.Response(201, json=record)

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
        record = {
            **source,
            "id": str(new_id),
            "project_id": str(project_id),
            "monitors": [],
            "live_message_id": None,
        }
        self.session_records[new_id] = record
        return httpx.Response(
            201, json={"session": record, "project": project, "message_id": None}
        )

    def _list_sessions(self) -> httpx.Response:
        return httpx.Response(200, json=list(self.session_records.values()))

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
            {**record, "user_id": str(uuid4())}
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
            # The real app's partial unique index: one streaming row per session.
            return httpx.Response(409, json={"detail": "A turn is already in progress"})
        body = json.loads(request.content)
        user_turn = FakeTurn(text=str(body["content"]))
        self.messages.setdefault(session_id, []).append(_message_row("user", user_turn))

        if session_id in self._hang_next:
            self._hang_next.discard(session_id)
            message_id = uuid4()
            self.hung_messages.add(message_id)
            self.messages[session_id].append(
                {
                    "id": str(message_id),
                    "role": "assistant",
                    "status": "streaming",
                    "parts": {"version": 1, "parts": []},
                    "created_at": "2024-01-01T00:00:00.000000",
                    "input_tokens": None,
                    "output_tokens": None,
                    "cache_read_tokens": None,
                    "cache_write_tokens": None,
                }
            )
            return httpx.Response(200, json={"message_id": str(message_id)})

        queue = self.scripts.get(session_id, [])
        if not queue:
            msg = f"FakeApp: no scripted turn left for session {session_id}"
            raise AssertionError(msg)
        turn = queue.pop(0)
        row = _message_row("assistant", turn)
        self.messages[session_id].append(row)
        message_id = UUID(row["id"])
        self._frames[message_id] = _sse_frames(turn)
        if session_id in self._mid_stream_failures:
            self._mid_stream_failures.discard(session_id)
            self._mid_stream_failure_messages.add(message_id)
        return httpx.Response(200, json={"message_id": str(message_id)})

    def _list_messages(self, session_id: UUID) -> httpx.Response:
        """List messages, first materializing any resume scripted since last call."""
        if session_id in self.foreign_sessions:
            return httpx.Response(404, json={"detail": "Session not found"})
        pending = self._pending_resumes.pop(session_id, [])
        for turn in pending:
            assert turn.event is not None, "only an event-turn belongs here"
            rows = self.messages.setdefault(session_id, [])
            rows.append(_message_row("event", turn, text=turn.event))
            rows.append(_message_row("assistant", turn))
        return httpx.Response(200, json=self.messages.get(session_id, []))

    def _events(self, session_id: UUID, message_id: UUID) -> httpx.Response:
        if message_id in self.hung_messages:

            async def _hang() -> AsyncIterator[bytes]:
                await asyncio.sleep(3600)
                yield b""  # pragma: no cover (never reached)

            return httpx.Response(200, content=_hang())

        if message_id not in self._frames:
            if self._settled_row(session_id, message_id):
                # A finished turn whose buffer is gone: the real route answers
                # a bare `done` and closes.

                async def _bare_done() -> AsyncIterator[bytes]:
                    yield b"event: done\ndata: {}\n\n"

                return httpx.Response(200, content=_bare_done())

            # A real, unread stream, not the `json=` shortcut's eagerly-read
            # bytes, so a client that inspects the body before reading it
            # sees the same ResponseNotRead a real streamed error would raise.
            async def _not_found() -> AsyncIterator[bytes]:
                yield json.dumps({"detail": "Message not found"}).encode()

            return httpx.Response(404, content=_not_found())
        frames = self._frames[message_id]

        if message_id in self._mid_stream_failure_messages:
            self._mid_stream_failure_messages.discard(message_id)

            async def _break_mid_stream() -> AsyncIterator[bytes]:
                first_event, first_data = frames[0]
                payload = f"event: {first_event}\ndata: {json.dumps(first_data)}\n\n"
                yield payload.encode()
                msg = "FakeApp: simulated mid-stream failure"
                raise httpx.ReadError(msg)

            return httpx.Response(200, content=_break_mid_stream())

        async def _replay() -> AsyncIterator[bytes]:
            for event, data in frames:
                yield f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()

        return httpx.Response(200, content=_replay())

    def _check(self, session_id: UUID, stage: str) -> httpx.Response:
        if stage in self.check_errors:
            status, detail = self.check_errors[stage]
            return httpx.Response(status, json={"detail": detail})
        scripted = self.checks.get(stage, FakeCheck(passed=True))

        def verdict(
            checker: str, findings: list[tuple[str, str, str]]
        ) -> dict[str, Any]:
            return {
                "checker": checker,
                "findings": [
                    {"level": level, "code": code, "msg": msg}
                    for level, code, msg in findings
                ],
            }

        return httpx.Response(
            200,
            json={
                "stage": stage,
                "run_prefixes": scripted.run_prefixes,
                "specs": verdict("specs", scripted.specs_findings),
                "passed": scripted.passed,
            },
        )

    def _artifact(self, session_id: UUID, name: str) -> httpx.Response:
        content = self.artifacts.get((session_id, name))
        if content is None:
            return httpx.Response(404, json={"detail": f"{name} does not exist yet"})
        return httpx.Response(200, json={"name": name, "content": content})

    def _figure(self, session_id: UUID, figure_id: str) -> httpx.Response:
        content = self.figures.get((session_id, figure_id))
        if content is None:
            return httpx.Response(404, json={"detail": "Figure not found"})
        return httpx.Response(
            200,
            content=content,
            headers={"content-type": _DEFAULT_FIGURE_CONTENT_TYPE},
        )

    def _run_status(self, run_id: UUID) -> httpx.Response:
        status = self.runs.get(run_id)
        if status is None:
            return httpx.Response(404, json={"detail": "Run not found"})
        return httpx.Response(200, json={"id": str(run_id), "status": status})

    def _settled_row(self, session_id: UUID, message_id: UUID) -> bool:
        return any(
            row["id"] == str(message_id) and row["status"] != "streaming"
            for row in self.messages.get(session_id, [])
        )

    def _live_message_id(self, session_id: UUID) -> str | None:
        for row in self.messages.get(session_id, []):
            if row["role"] == "assistant" and row["status"] == "streaming":
                return str(row["id"])
        return None

    def settle_hung(self, session_id: UUID, turn: FakeTurn) -> None:
        """Finish a hung streaming row with `turn`'s content, the way a real
        turn ends after the client gave up on its stream."""
        for row in self.messages.get(session_id, []):
            if row["role"] == "assistant" and row["status"] == "streaming":
                row["status"] = turn.status
                row["parts"] = {"version": 1, "parts": _turn_parts(turn, turn.text)}
                self.hung_messages.discard(UUID(row["id"]))
                return

    def _get_session(self, session_id: UUID) -> httpx.Response:
        record = self.session_records.get(session_id)
        if record is None:
            return httpx.Response(404, json={"detail": "Session not found"})
        record["live_message_id"] = self._live_message_id(session_id)
        return httpx.Response(200, json=record)

    def _call(self, call_id: str) -> httpx.Response:
        detail = self.calls_detail.get(call_id)
        if detail is None:
            return httpx.Response(404, json={"detail": "Call not found"})
        return httpx.Response(200, json=detail)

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

    def _get_project_report(self, project_id: UUID) -> httpx.Response:
        report_id = self.project_reports.get(project_id)
        if report_id is None:
            report_id = uuid4()
            self.project_reports[project_id] = report_id
            self.reports[report_id] = {
                "id": str(report_id),
                "name": "Project report",
                "project_id": str(project_id),
                "markdown": self.new_project_report_markdown,
                "effective_role": "owner",
                "created_at": "2024-01-01T00:00:00.000000",
                "updated_at": "2024-01-01T00:00:00.000000",
            }
        return httpx.Response(200, json=self.reports[report_id])

    def _list_project_figures(self, project_id: UUID) -> httpx.Response:
        rows = [
            {"id": fid, **bundle["meta"]}
            for (pid, fid), bundle in self.project_figures.items()
            if pid == project_id
        ]
        return httpx.Response(200, json=rows)

    def _project_figure_file(
        self, project_id: UUID, figure_id: str, file: str
    ) -> httpx.Response:
        bundle = self.project_figures.get((project_id, figure_id))
        if bundle is None:
            return httpx.Response(404, json={"detail": "Figure not found"})
        key = "figure" if file == "figure.json" else "meta"
        return httpx.Response(200, json=bundle[key])

    def _upload_network(self, request: httpx.Request) -> httpx.Response:
        if self.uploads_starting > 0:
            self.uploads_starting -= 1
            return httpx.Response(
                503, json={"detail": "Task backend is starting up, retry shortly"}
            )
        content_type = request.headers.get("content-type", "")
        assert content_type.startswith("multipart/form-data"), content_type
        body = request.content
        project_match = re.search(rb'name="project_id"\r\n\r\n([0-9a-fA-F-]{36})', body)
        file_match = re.search(rb'name="file"; filename="([^"]+)"', body)
        assert project_match is not None, body[:200]
        assert file_match is not None, body[:200]
        task_id = f"task-{uuid4().hex[:8]}"
        self.uploads.append(
            (
                UUID(project_match.group(1).decode()),
                file_match.group(1).decode(),
                len(body),
            )
        )
        return httpx.Response(
            202,
            json={
                "task_id": task_id,
                "status_url": f"/api/v1/tasks/status/{task_id}",
                "message": "Task queued. Poll status_url for results.",
            },
        )

    def _task_status(self, task_id: str) -> httpx.Response:
        seen = self._task_polls_seen.get(task_id, 0)
        self._task_polls_seen[task_id] = seen + 1
        if task_id in self.failing_tasks:
            state, error = "FAILURE", "import failed"
        elif seen >= self.task_polls_needed:
            state, error = "SUCCESS", None
        else:
            state, error = "PENDING", None
        return httpx.Response(
            200,
            json={
                "task_id": task_id,
                "state": state,
                "message": None,
                "current": None,
                "total": None,
                "result": {"data": {"network_id": str(UUID(int=1))}}
                if state == "SUCCESS"
                else None,
                "error": error,
            },
        )
