"""Agent session route authorization and behavior."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session, object_session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.agent.sessions import stream_session
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentMonitor,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    MessageStatus,
    MonitorKind,
    MonitorState,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    Run,
    RunStatus,
    TitleSource,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.schemas.agent import (
    AgentSessionSummary,
    AgentSessionView,
    MonitorResponse,
)
from pypsa_app.backend.schemas.session_events import TextDeltaFrame
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import session_view as session_view_module
from pypsa_app.backend.services.agent.announce import announce_session
from pypsa_app.backend.services.agent.session_log import (
    MemorySessionLog,
    publish,
)
from pypsa_app.backend.services.agent.session_report import save_session_report
from pypsa_app.backend.services.agent.session_view import (
    message_frame,
    session_summaries,
    session_view,
)
from pypsa_app.backend.services.reports.document import create_report
from pypsa_app.backend.services.runs import dispatch as dispatch_module
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.workdir.paths import (
    create_session_dir,
    project_dir,
    read_report_file,
    session_dir,
)
from tests.helpers.agent import capture_opened_turns
from tests.helpers.agent_llm import seed_agent_models
from tests.helpers.compute import FakeComputeBackend
from tests.helpers.git import mark_checkout
from tests.helpers.users import add_member, authenticate_as, editor_access

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture(autouse=True)
def _default_model(db: Session) -> None:
    """One curated `default-model` row keeps the assistant `ready`, a test needing
    another set replaces it."""
    seed_agent_models(db, "default-model")


@pytest.fixture(autouse=True)
def _stub_backend_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_add_backend` inserts a real row so dispatch and allowlist logic run for real.

    Every row resolves to a cheap stub, the adapter contract is tested elsewhere.
    """
    monkeypatch.setattr(
        dispatch_module,
        "compute_backend_for",
        lambda _row: FakeComputeBackend(),
    )


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The agent and version routers mounted at their production prefixes."""
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (version_router, f"{API_V1_PREFIX}/version"),
        mode="server",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database.

    A fresh app rather than swapping the shared app's override in place,
    since the two clients need to act as distinct users in the same test.
    """
    stranger = add_user(db)

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, stranger.id)

    other_app = FastAPI()
    install_exception_handlers(other_app)
    other_app.include_router(agent_router, prefix=AGENT_PREFIX)
    other_app.dependency_overrides[get_current_user_optional] = _override
    # Shares the primary app's session log, as two replicas on one Redis would.
    other_app.state.session_log = app.state.session_log
    return TestClient(other_app)


def test_concurrent_edits_on_different_snippets_both_persist(
    engine_db: Session,
) -> None:
    """Two writers at once: the row lock serialises them (Postgres; SQLite's
    single writer is covered sequentially above)."""
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("row lock only exercised on Postgres")
    from concurrent.futures import ThreadPoolExecutor

    from pypsa_app.backend.services.agent.session_report import edit_session_report

    user = add_user(engine_db)
    project = _add_project(engine_db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    engine_db.add(session)
    engine_db.flush()
    create_session_dir(project, session.id)
    engine_db.commit()
    edit_session_report(engine_db, editor_access(project, user), session, "", "one two")

    def work(old: str, new: str) -> None:
        with new_session() as db2:
            s2 = db2.get(AgentSession, session.id)
            edit_session_report(db2, editor_access(s2.project, user), s2, old, new)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(work, "one", "1"), pool.submit(work, "two", "2")]
        for f in futures:
            f.result()

    engine_db.refresh(session)
    assert read_report_file(project, session.report_id) == "1 2"


def _create_session(agent_client, project_id: str) -> str:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "chat", "project_id": project_id}
    )
    assert r.status_code == 201
    return r.json()["id"]


def test_session_create_rejects_a_model_outside_the_allowed_list(
    agent_client, db: Session
) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "model": "not-allowed",
            "project_id": str(project.id),
        },
    )
    assert r.status_code == 422
    assert r.json()["detail"] == "Model is not in the allowed list"

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "model": "model-a", "project_id": str(project.id)},
    )
    assert r.status_code == 201
    assert r.json()["model"] == "model-a"


def test_session_model_selection(agent_client, db: Session) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a", "model-b")
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "project_id": str(project.id)},
    )
    assert r.status_code == 201
    assert r.json()["model"] is None

    session_id = r.json()["id"]
    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "model-b"}
    )
    assert r.status_code == 200
    assert r.json()["model"] == "model-b"

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "not-allowed"}
    )
    assert r.status_code == 422

    # An empty body says nothing about the model, so it keeps the one it has.
    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={})
    assert r.status_code == 200
    assert r.json()["model"] == "model-b"

    # An explicit null is what resets it to the instance default.
    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": None}
    )
    assert r.status_code == 200
    assert r.json()["model"] is None

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "x", "model": "not-allowed", "project_id": str(project.id)},
    )
    assert r.status_code == 422


def test_update_other_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = other_user_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": None}
    )
    assert r.status_code == 404


def test_new_session_has_no_skills_and_no_switching_fields(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")

    assert r.status_code == 200, r.text
    assert "agent_options" not in r.json()
    assert "active_agent" not in r.json()
    row = db.get(AgentSession, uuid.UUID(session_id))
    assert row is not None
    assert row.skills == []


def test_activate_routes_are_gone(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/activate-agent",
        json={"agent": "assistant"},
    )

    assert r.status_code in (404, 405)


def test_create_session_creates_its_dir_eagerly(
    agent_client: TestClient, db: Session
) -> None:
    """A session with a project gets its `sessions/{id}/` dir at create time,
    with no clone gate. Artifacts are usable from turn one."""
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "project_id": str(project.id)},
    )
    assert r.status_code == 201, r.text
    session_id = uuid.UUID(r.json()["id"])

    assert session_dir(project, session_id).is_dir()


def test_session_crud(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    assert [s["id"] for s in listed] == [session_id]
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 204
    )
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


def test_deleting_a_session_keeps_its_report(
    agent_client: TestClient, db: Session
) -> None:
    """A report is a project deliverable, not scratch space that dies with
    its chat: the FK is SET NULL, so the row survives its session's delete."""
    admin = db.scalars(select(User).where(User.username == "system")).one()
    project = _add_project(db, admin)
    session = AgentSession(user_id=admin.id, project_id=project.id)
    db.add(session)
    db.commit()
    report = save_session_report(
        db, editor_access(project, admin), session, expected=None, markdown="x"
    )
    report_id = report.id
    session_id = session.id

    r = agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 204

    db.expire_all()
    remaining = db.scalars(
        select(AgentSession).where(AgentSession.id == session_id)
    ).first()
    assert remaining is None
    report = db.get(Report, report_id)
    assert report is not None
    assert report.project_id == project.id


def test_get_session_returns_own_session(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == session_id
    assert body["monitors"] == []
    assert body["live_message_id"] is None


@pytest.mark.parametrize("status", ["queued", "streaming"])
def test_get_session_live_message_id_tracks_the_open_message(
    agent_client, db: Session, status: str
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    message = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status=status
    )
    db.add(message)
    db.commit()

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert body["live_message_id"] == str(message.id)


@pytest.mark.parametrize("status", ["queued", "streaming"])
def test_list_sessions_live_message_id_tracks_the_open_message(
    agent_client, db: Session, status: str
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    message = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status=status
    )
    db.add(message)
    db.commit()

    assert _session_row(agent_client, session_id)["live_message_id"] == str(message.id)


def test_get_session_attaches_monitors(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching the clone",
    )

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert [m["id"] for m in body["monitors"]] == [str(monitor.id)]


def test_get_other_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_get_random_session_id_is_404(agent_client) -> None:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{uuid.uuid4()}")
    assert r.status_code == 404


def _link_run(
    app: FastAPI,
    db: Session,
    session_id: str,
    *,
    status: RunStatus,
) -> Run:
    session = db.get(AgentSession, uuid.UUID(session_id))
    project = Project(name="p")
    project.members.append(
        ProjectMember(user_id=session.user_id, role=ProjectRole.OWNER)
    )
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        backend_id=_add_backend(app, db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()
    return run


def _session_row(agent_client, session_id: str) -> dict:
    return agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()


def test_session_monitors_empty_without_armed_monitors(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    assert _session_row(agent_client, session_id)["monitors"] == []


def test_session_monitors_lists_run_and_task_ordered_by_arming_time(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.RUNNING)
    run_monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    clone_monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching the clone",
    )

    monitors = _session_row(agent_client, session_id)["monitors"]

    assert [m["id"] for m in monitors] == [str(run_monitor.id), str(clone_monitor.id)]
    assert monitors[0]["kind"] == "run"
    assert monitors[0]["subject_id"] == str(run.id)
    assert monitors[0]["run_status"] == "RUNNING"
    assert monitors[1]["kind"] == "clone"
    assert monitors[1]["run_status"] is None


def test_session_monitors_shows_a_fired_monitor_as_pending_until_delivered(
    agent_client, db: Session
) -> None:
    """A settled (fired/expired) monitor stays in the monitors list, with its
    settled state and ``settled_at``, until ``delivered_message_id`` is set --
    it disappears only once the resume turn's event message actually claims
    it, never merely on settling."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    monitors = _session_row(agent_client, session_id)["monitors"]
    assert [m["id"] for m in monitors] == [str(monitor.id)]
    assert monitors[0]["state"] == "fired"
    assert monitors[0]["settled_at"] is not None

    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    assert _session_row(agent_client, session_id)["monitors"] == []


def test_post_message_delivers_a_fired_monitor_inline_and_clears_it(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    """A monitor fired before the user's next message must not wait on a
    resume turn that will never come: opening that turn claims it inline
    through `monitor_context`, stamping `delivered_message_id` with the new
    turn's own prompt row, so the outcome reaches the model right away and
    the monitor drops out of the session's `monitors` list for good instead
    of showing "pending" forever."""
    specs = capture_opened_turns(monkeypatch)

    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()
    assert _session_row(agent_client, session_id)["monitors"] != []

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "what happened?"},
    )
    assert r.status_code == 200

    # The note delivery happened: the opened turn's own spec carried it.
    assert len(specs[0].monitors["notes"]) == 1
    assert str(run.id) in specs[0].monitors["notes"][0]

    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()["monitors"]
        == []
    )
    with new_session() as fresh:
        refreshed = fresh.get(AgentMonitor, monitor.id)
        assert refreshed is not None
        prompt_row = fresh.scalars(
            select(AgentMessage).where(
                AgentMessage.session_id == uuid.UUID(session_id),
                AgentMessage.role == "user",
            )
        ).one()
        assert refreshed.delivered_message_id == prompt_row.id


def test_session_monitors_drops_a_cleared_monitor(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    run = _link_run(agent_client.app, db, session_id, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="cfg.yaml",
        message="watching the run",
    )
    monitor.state = MonitorState.CLEARED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    assert _session_row(agent_client, session_id)["monitors"] == []


def test_agent_session_summary_model_validate_does_not_select_monitor_rows(
    agent_client, db: Session
) -> None:
    """``model_validate(session)`` must never touch (and so never lazy-load)
    ``AgentSession.monitor_rows``. An earlier fix routed the field through a
    ``mode="before"`` validator that discarded the rows only after
    ``from_attributes`` had already loaded them, one query per session in
    ``list_sessions``.
    """
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    session = db.get(AgentSession, uuid.UUID(session_id))
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="a.yaml",
        message="watching",
    )
    db.expire_all()
    fresh = db.get(AgentSession, uuid.UUID(session_id))

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        AgentSessionSummary.model_validate(fresh)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert not any("agent_monitors" in s for s in statements)


def test_agent_session_view_explicit_monitors_kwarg_survives_validation() -> None:
    """A direct construction with ``monitors=[...]`` must keep the value, the
    field name carries no alias or before-validator that could silently
    empty it, unlike the earlier (buggy) fix for the ORM name collision.
    """
    monitor = MonitorResponse(
        id=uuid.uuid4(),
        kind="run",
        subject_id=uuid.uuid4(),
        name="a.yaml",
        state="armed",
        started_at=datetime.now(UTC),
    )

    response = AgentSessionView(
        seq="0-0",
        id=uuid.uuid4(),
        name="s",
        model=None,
        project_id=uuid.uuid4(),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        monitors=[monitor],
    )

    assert response.monitors == [monitor]


def test_event_role_message_serializes(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    db.add(
        AgentMessage(
            session_id=uuid.UUID(session_id),
            role="event",
            parts={
                "version": 1,
                "parts": [
                    {"type": "text", "text": "Run finished with status COMPLETED."},
                    {"type": "run-ref", "run_id": str(uuid.uuid4()), "name": "cfg"},
                ],
            },
        )
    )
    db.commit()

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 200
    msg = r.json()[0]
    assert msg["role"] == "event"
    assert [p["type"] for p in msg["parts"]["parts"]] == ["text", "run-ref"]


def _seed_reply(
    db: Session,
    session_id: str,
    role: str,
    text: str,
    *,
    prompt_id: uuid.UUID | None = None,
    active: bool = True,
    status: str = "complete",
    seconds: int = 0,
) -> AgentMessage:
    message = AgentMessage(
        session_id=uuid.UUID(session_id),
        role=role,
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
        status=status,
        prompt_id=prompt_id,
        active=active,
        created_at=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds),
    )
    db.add(message)
    db.commit()
    return message


def _listed(agent_client, session_id: str) -> dict[str, dict]:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 200
    return {m["parts"]["parts"][0]["text"]: m for m in r.json()}


def test_list_hides_superseded_rows_and_versions_the_last_reply(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    prompt = _seed_reply(db, session_id, "user", "q", seconds=0)
    _seed_reply(
        db, session_id, "assistant", "v1", prompt_id=prompt.id, active=False, seconds=1
    )
    _seed_reply(db, session_id, "assistant", "v2", prompt_id=prompt.id, seconds=2)

    listed = _listed(agent_client, session_id)

    assert set(listed) == {"q", "v2"}
    assert (listed["v2"]["version_index"], listed["v2"]["version_count"]) == (2, 2)
    assert listed["q"]["version_index"] is None


def test_list_versions_are_null_on_frozen_and_single_version_replies(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, session_id, "user", "q1", seconds=0)
    _seed_reply(
        db,
        session_id,
        "assistant",
        "a1-old",
        prompt_id=first.id,
        active=False,
        seconds=1,
    )
    _seed_reply(db, session_id, "assistant", "a1", prompt_id=first.id, seconds=2)
    second = _seed_reply(db, session_id, "user", "q2", seconds=3)
    _seed_reply(db, session_id, "assistant", "a2", prompt_id=second.id, seconds=4)

    listed = _listed(agent_client, session_id)

    for text in ("a1", "a2"):
        assert listed[text]["version_index"] is None
        assert listed[text]["version_count"] is None


def test_other_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def _assert_every_route_is_404(agent_client: TestClient, session_id: str) -> None:
    """Every read and write on someone else's session 404s, uniformly."""
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").status_code
        == 404
    )
    assert (
        agent_client.patch(
            f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "x"}
        ).status_code
        == 404
    )
    assert (
        agent_client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
        ).status_code
        == 404
    )
    assert (
        agent_client.get(
            f"{AGENT_PREFIX}/sessions/{session_id}/events?message={uuid.uuid4()}"
        ).status_code
        == 404
    )
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    )


def test_a_stranger_is_404_on_every_route_of_someone_elses_session(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _assert_every_route_is_404(other_user_client, session_id)


def test_another_project_member_is_404_on_someone_elses_session(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """A session is private to its creator, unlike shared state such as a network."""
    project = _add_project(db, _caller(db))
    session_id = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    ).json()["id"]
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)

    _assert_every_route_is_404(agent_client, session_id)


def test_an_admin_is_404_on_someone_elses_session(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """Even the admin capability stops at session privacy. The admin-only
    door is routes/admin/sessions.py instead of a widened ordinary route."""
    stranger = add_user(db)
    authenticate_as(app, stranger)
    project = _add_project(db, stranger)
    session_id = _create_session(agent_client, str(project.id))
    authenticate_as(app, _caller(db))

    _assert_every_route_is_404(agent_client, session_id)


def _put_in_project(db: Session, session_id: str, *, instance_visible: bool) -> None:
    session = db.get(AgentSession, uuid.UUID(session_id))
    project = Project(
        name="p",
        instance_visible=instance_visible,
    )
    project.members.append(
        ProjectMember(user_id=session.user_id, role=ProjectRole.OWNER)
    )
    db.add(project)
    db.flush()
    session.project_id = project.id
    db.commit()


def test_a_strangers_session_stays_hidden_even_in_a_public_project(
    agent_client, other_user_client, db: Session
) -> None:
    """``instance_visible`` only ever widens project access, never who may
    reach someone else's session."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def test_session_in_a_private_project_stays_hidden(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=False)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    assert r.status_code == 404


def test_a_stranger_never_sees_another_s_session_in_their_list(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)

    assert other_user_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


def _caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return db.scalar(select(User).where(User.username == "system"))


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def test_session_post_ignores_instructions(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    assert r.status_code == 201
    assert "instructions" not in r.json()


def test_session_rename(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


def test_null_name_patch_is_a_no_op(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": None})

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


def test_empty_patch_leaves_name_and_model_alone(agent_client, db: Session) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}",
        json={"name": "Q1 scenarios", "model": "model-a"},
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={})

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"
    assert r.json()["model"] == "model-a"


def test_patching_only_the_model_keeps_the_name(agent_client, db: Session) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "model-a"}
    )

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"
    assert r.json()["model"] == "model-a"


def test_renaming_another_users_session_is_404(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = other_user_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "mine now"}
    )

    assert r.status_code == 404


def test_omitted_project_id_is_422(agent_client) -> None:
    res = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"name": "c"})

    assert res.status_code == 422


def test_a_session_can_be_created_inside_a_project(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 201
    assert res.json()["project_id"] == str(project.id)


def test_creating_a_session_in_someone_elses_project_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    stranger_project = _add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "c", "project_id": str(stranger_project.id)},
    )

    assert res.status_code == 404


def test_viewer_creating_a_session_is_403(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 403


def test_editor_creating_a_session_succeeds(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 201
    assert res.json()["project_id"] == str(project.id)


def test_creating_a_session_with_a_report_binds_it(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    report = create_report(db, editor_access(project), "Overview", "")

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(report.id),
        },
    )

    assert res.status_code == 201, res.text
    assert res.json()["report_id"] == str(report.id)
    session = db.get(AgentSession, uuid.UUID(res.json()["id"]))
    assert session is not None
    assert session.report_id == report.id


def test_creating_a_session_with_a_report_in_another_project_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    """A report id never leaks across projects: a report the caller can edit
    in a different project is refused the same as an unknown one."""
    project = _add_project(db, _caller(db))
    other_project = _add_project(db, _caller(db))
    report = create_report(db, editor_access(other_project), "Elsewhere", "")

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(report.id),
        },
    )

    assert res.status_code == 404


def test_creating_a_session_with_an_unknown_report_id_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(uuid.uuid4()),
        },
    )

    assert res.status_code == 404


def test_viewer_with_a_report_id_is_403_before_the_report_is_looked_at(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    report = create_report(db, editor_access(project), "Overview", "")
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "c",
            "project_id": str(project.id),
            "report_id": str(report.id),
        },
    )

    assert res.status_code == 403


def test_creating_a_session_without_a_report_id_leaves_it_null(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")

    assert r.json()["report_id"] is None


def test_session_list_filters_by_project(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    inside = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "in", "project_id": str(project.id)}
    ).json()["id"]
    other_project = _add_project(db, _caller(db))
    _create_session(agent_client, str(other_project.id))

    in_project = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [s["id"] for s in in_project.json()] == [inside]


def test_post_message_starts_turn(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    specs = capture_opened_turns(monkeypatch)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hello"}
    )
    assert r.status_code == 200
    assert specs[0].prompt == "hello"
    assert specs[0].history == []

    messages = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["status"] == "queued"
    assert messages[1]["id"] == r.json()["message_id"]


@pytest.fixture
def stub_turn(monkeypatch) -> None:
    capture_opened_turns(monkeypatch)


def _default_session(agent_client, project_id: str) -> str:
    """A session left at the default name, the one titling is allowed to rename."""
    r = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"project_id": project_id})
    assert r.status_code == 201
    assert r.json()["name"] == "New session"
    return r.json()["id"]


def _post(agent_client, session_id: str, content: str) -> httpx.Response:
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": content}
    )


def test_viewer_demoted_after_starting_a_session_gets_403_on_next_message(
    app: FastAPI, agent_client, db: Session, stub_turn
) -> None:
    """The project role is re-checked on every turn, not just at session creation."""
    project = _add_project(db, add_user(db))
    editor = add_user(db)
    member = add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    session_id = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    ).json()["id"]
    assert _post(agent_client, session_id, "hello").status_code == 200

    member.role = ProjectRole.VIEWER
    db.commit()

    r = _post(agent_client, session_id, "again")
    assert r.status_code == 403


def test_demoted_viewer_gets_403_from_every_editor_session_route(
    app: FastAPI, agent_client, db: Session, stub_turn
) -> None:
    project = _add_project(db, add_user(db))
    editor = add_user(db)
    member = add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    session_id = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    ).json()["id"]
    member.role = ProjectRole.VIEWER
    db.commit()
    message_id = uuid.uuid4()
    base = f"{AGENT_PREFIX}/sessions/{session_id}/messages"

    assert _post(agent_client, session_id, "x").status_code == 403
    assert agent_client.post(f"{base}/{message_id}/regenerate").status_code == 403
    r = agent_client.put(f"{base}/{message_id}/active-version", json={"index": 1})
    assert r.status_code == 403


def test_session_summaries_read_no_relation_and_carry_no_monitors(
    db: Session,
) -> None:
    user = _caller(db)
    project = _add_project(db, user)
    sessions = [AgentSession(user_id=user.id, project_id=project.id) for _ in range(10)]
    db.add_all(sessions)
    db.commit()

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        summaries = session_summaries(sessions)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert len(summaries) == 10
    assert not any("agent_monitors" in s or "agent_messages" in s for s in statements)
    assert "monitors" not in summaries[0].model_dump()


def test_session_view_issues_one_monitor_query(db: Session) -> None:
    user = _caller(db)
    project = _add_project(db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        view = asyncio.run(session_view(MemorySessionLog(), db, user, session))
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert view.seq == "0-0"
    assert sum("agent_monitors" in s for s in statements) == 1


def test_session_view_reads_the_log_head_before_the_rows(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _caller(db)
    session = AgentSession(user_id=user.id, project_id=_add_project(db, user).id)
    db.add(session)
    db.commit()
    order: list[str] = []

    class RecordingLog(MemorySessionLog):
        async def head(self, session_id: uuid.UUID) -> str:
            order.append("head")
            return await super().head(session_id)

    real = session_view_module._view_fields

    def recording_fields(*args, **kwargs):
        order.append("rows")
        return real(*args, **kwargs)

    monkeypatch.setattr(session_view_module, "_view_fields", recording_fields)

    asyncio.run(session_view(RecordingLog(), db, user, session))

    assert order == ["head", "rows"]


async def test_session_view_shows_a_rename_published_before_the_head(
    db: Session,
) -> None:
    user = _caller(db)
    session = AgentSession(
        user_id=user.id, project_id=_add_project(db, user).id, name="old"
    )
    db.add(session)
    db.commit()
    assert session.name == "old"
    with new_session() as other:
        row = other.get(AgentSession, session.id)
        row.name = "new"
        other.commit()
    log = MemorySessionLog()
    await announce_session(log, session.id)

    view = await session_view(log, db, user, session)

    assert view.name == "new"


async def test_stream_session_fixes_its_cursor_before_the_body_iterates(
    db: Session,
) -> None:
    user = _caller(db)
    session = AgentSession(user_id=user.id, project_id=_add_project(db, user).id)
    db.add(session)
    db.commit()
    log = MemorySessionLog()
    await publish(log, session.id, [TextDeltaFrame(message_id=uuid.uuid4(), delta="a")])

    response = await stream_session(session.id, db, user, log)
    [late] = await publish(
        log, session.id, [TextDeltaFrame(message_id=uuid.uuid4(), delta="b")]
    )

    first = await asyncio.wait_for(anext(response.body_iterator), 5)
    assert str(first).startswith(f"id: {late}\n")


def test_get_session_returns_the_view_with_a_fresh_seq_and_the_open_row(
    agent_client, db: Session, monkeypatch
) -> None:
    capture_opened_turns(monkeypatch)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    fresh = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    assert (fresh["seq"], fresh["messages"], fresh["monitors"]) == ("0-0", [], [])
    assert fresh["live_message_id"] is None

    started = _post(agent_client, session_id, "hello").json()["message_id"]
    view = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    assert view["live_message_id"] == started
    assert view["seq"] != "0-0"
    reply = next(m for m in view["messages"] if m["id"] == started)
    assert reply["status"] == "queued"
    assert reply["failure"] is None
    assert reply["parts_seq"] == "0-0"


def test_the_session_lists_return_summaries_without_monitors(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()

    row = next(s for s in listed if s["id"] == session_id)
    assert set(row) == {"id", "name", "project_id", "model", "updated_at"}


def _name(agent_client, session_id: str) -> str:
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    return next(s["name"] for s in listed if s["id"] == session_id)


def test_first_message_titles_session(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    _post(agent_client, session_id, "  What is\n the peak   load?  ")
    assert _name(agent_client, session_id) == "What is the peak load?"


def test_long_first_message_is_truncated(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    _post(agent_client, session_id, "x" * 300)
    name = _name(agent_client, session_id)
    assert len(name) == 80
    assert name.endswith("…")


def test_second_message_keeps_title(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    _post(agent_client, session_id, "first")
    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    _post(agent_client, session_id, "second")
    assert _name(agent_client, session_id) == "first"


def test_untitled_session_is_not_retitled_by_a_later_message(
    agent_client, stub_turn, db: Session
) -> None:
    """A blank first message leaves the default name, no later message fills it.

    A blank message needs a skill invocation to be accepted at all.
    """
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    assert _post(agent_client, session_id, "   ").status_code == 422
    blank_invocation = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "   ", "skill": "study"},
    )
    assert blank_invocation.status_code == 200
    assert _name(agent_client, session_id) == "New session"

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    _post(agent_client, session_id, "what is the peak load?")
    assert _name(agent_client, session_id) == "New session"


def test_custom_session_name_survives_first_message(
    agent_client, stub_turn, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _post(agent_client, session_id, "hello")
    assert _name(agent_client, session_id) == "chat"


def test_messages_expose_usage(agent_client, stub_turn, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _default_session(agent_client, str(project.id))
    r = _post(agent_client, session_id, "hello")
    assistant = db.get(AgentMessage, uuid.UUID(r.json()["message_id"]))
    assistant.input_tokens = 120
    assistant.output_tokens = 34
    db.commit()

    messages = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages").json()
    assert (messages[0]["input_tokens"], messages[0]["output_tokens"]) == (None, None)
    assert (messages[1]["input_tokens"], messages[1]["output_tokens"]) == (120, 34)


def test_second_message_while_a_turn_is_open_conflicts(
    agent_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    capture_opened_turns(monkeypatch)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "a"}
    )
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "b"}
    )
    assert r.status_code == 409


def test_events_for_a_settled_row_with_an_empty_log_synthesises_its_settled_frame(
    agent_client, db: Session, monkeypatch
) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.services.agent.session_stream.SSE_WAIT", 0.05
    )
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    finished = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="complete"
    )
    db.add(finished)
    db.commit()

    with agent_client.stream(
        "GET", f"{AGENT_PREFIX}/sessions/{session_id}/events?message={finished.id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert body.startswith("event: message\ndata: ")
    assert '"status":"complete"' in body


def test_events_for_a_streaming_row_read_the_log_and_leave_the_row(
    agent_client, app: FastAPI, db: Session
) -> None:
    """The filter replays the message's frames from the log start, ends at its
    settled frame and never touches the row."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    live = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(live)
    db.commit()
    settled = message_frame(live)
    settled.message.status = MessageStatus.COMPLETE
    asyncio.run(
        publish(
            app.state.session_log,
            uuid.UUID(session_id),
            [TextDeltaFrame(message_id=live.id, delta="a"), settled],
        )
    )

    with agent_client.stream(
        "GET", f"{AGENT_PREFIX}/sessions/{session_id}/events?message={live.id}"
    ) as resp:
        body = "".join(chunk for chunk in resp.iter_text())
    assert body.count("event: text-delta") == 1
    assert body.rstrip().splitlines()[-2].startswith("event: message")

    db.refresh(live)
    assert live.status == "streaming"
    assert live.completed_at is None


def test_a_stranger_cannot_reach_someone_else_s_orphan(
    agent_client, other_user_client, db: Session
) -> None:
    """A stranger 404s outright and never touches the orphaned row."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)
    orphan = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="streaming"
    )
    db.add(orphan)
    db.commit()
    db.refresh(orphan)

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/events?message={orphan.id}"
    )
    assert r.status_code == 404

    db.refresh(orphan)
    assert orphan.status == "streaming"


def test_events_cannot_tail_another_users_live_buffer(
    agent_client, other_user_client, app: FastAPI, db: Session, monkeypatch
) -> None:
    """The turn log is keyed only by message id; the route must still reject
    subscribing to it through a session the caller does not own, even while
    the turn is actively streaming."""
    project = _add_project(db, _caller(db))
    a_session_id = _create_session(agent_client, str(project.id))
    a_message = AgentMessage(
        session_id=uuid.UUID(a_session_id),
        role="assistant",
        parts={},
        status="streaming",
    )
    db.add(a_message)
    db.commit()
    db.refresh(a_message)

    stranger = db.scalars(select(User).where(User.username != "system")).one()
    stranger_project = _add_project(db, stranger)
    b_session_id = other_user_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "b-chat", "project_id": str(stranger_project.id)},
    ).json()["id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{b_session_id}/events?message={a_message.id}"
    )
    assert r.status_code == 404

    db.refresh(a_message)
    assert a_message.status == "streaming", "must not touch another user's live turn"


def test_version_reports_agent_ready(agent_client) -> None:
    assert agent_client.get(f"{API_V1_PREFIX}/version/").json()["agent"] == "ready"


# --- back-channel run endpoints -------------------------------------------


def _add_backend(app: FastAPI, db: Session, name: str = "local") -> ComputeBackendRow:
    b = ComputeBackendRow(name=name, type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b


_WORKFLOW = "https://github.com/PyPSA/pypsa-eur"


def _mark_workflow_cloned(project: Project) -> None:
    """Drop the ``.git`` marker ``has_workflow`` checks for.

    Only the presence check needs satisfying here, not a real git repository.
    """
    project.workflow_sha = "a" * 40
    object_session(project).commit()
    mark_checkout(project_dir(project))


# --- back-channel live run --------------------------------------------------


# --- back-channel workflow ------------------------------------------------


# --- POST /agent/monitors --------------------------------------------------


def test_session_title_source_follows_how_the_name_was_set(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    pid = str(project.id)

    r = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"project_id": pid})
    default_id = uuid.UUID(r.json()["id"])
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "chat", "project_id": pid}
    )
    named_id = uuid.UUID(r.json()["id"])

    db.expire_all()
    assert db.get(AgentSession, default_id).title_source == TitleSource.DERIVED
    assert db.get(AgentSession, named_id).title_source == TitleSource.USER

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{default_id}", json={"model": None}
    )
    db.expire_all()
    assert db.get(AgentSession, default_id).title_source == TitleSource.DERIVED

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{default_id}", json={"name": "Renamed"}
    )
    assert r.status_code == 200
    db.expire_all()
    assert db.get(AgentSession, default_id).title_source == TitleSource.USER
