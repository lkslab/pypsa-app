"""Agent session routes: turns, view queries, titles and usage."""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent.sessions import stream_session
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    ProjectRole,
    TitleSource,
)
from pypsa_app.backend.schemas.session_events import TextDeltaFrame
from pypsa_app.backend.services.agent import session_view as session_view_module
from pypsa_app.backend.services.agent.announce import announce_session
from pypsa_app.backend.services.agent.session_log import (
    MemorySessionLog,
    publish,
)
from pypsa_app.backend.services.agent.session_view import (
    session_summaries,
    session_view,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.backend.api.routes.agent.helpers import (
    AGENT_PREFIX,
    _add_project,
    _caller,
    _create_session,
    _session_row,
    add_user,
)
from tests.support.agent import capture_opened_turns
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_member, authenticate_as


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

    messages = _session_row(agent_client, session_id)["messages"]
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

    started = _post(agent_client, session_id, "hello").json()["message_id"]
    view = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    assert view["seq"] != "0-0"
    open_rows = [
        m["id"] for m in view["messages"] if m["status"] in ("queued", "streaming")
    ]
    assert open_rows == [started]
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
    assert set(row) == {
        "id",
        "name",
        "project_id",
        "model",
        "parent_session_id",
        "parent_message_id",
        "updated_at",
    }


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
    """A blank topic opener leaves the default name, no later message fills it."""
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_workflow="alpha")
    project = _add_project(db, _caller(db))
    created = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"project_id": str(project.id), "topic": "alpha"},
    )
    assert created.status_code == 201
    session_id = created.json()["id"]
    assert _post(agent_client, session_id, "   ").status_code == 200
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

    messages = _session_row(agent_client, session_id)["messages"]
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


def test_version_reports_agent_ready(agent_client) -> None:
    assert agent_client.get(f"{API_V1_PREFIX}/version/").json()["agent"] == "ready"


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
