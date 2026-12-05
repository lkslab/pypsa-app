"""Agent session routes: create, CRUD, visibility, rename and report binding."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentSession,
    BoardEntry,
    EntryOrigin,
    LedgerEntry,
    LedgerKind,
    MessageStatus,
    Meter,
    MonitorKind,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    Study,
    User,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.session_view import message_frame
from pypsa_app.backend.services.agent.turn_input import build_turn_input
from pypsa_app.backend.services.agent.versions import BLANK_TOPIC_PROMPT, last_reply
from pypsa_app.backend.services.metering import record_usage
from pypsa_app.backend.services.reports.document import create_report, edit_report
from pypsa_app.backend.services.study.asks import open_batch
from pypsa_app.backend.workdir.paths import (
    session_dir,
)
from tests.backend.api.routes.agent.helpers import (
    AGENT_PREFIX,
    _add_project,
    _caller,
    _create_session,
    _session_row,
    add_user,
)
from tests.support.agent import instructions_text, networks_payload
from tests.support.agent_llm import seed_agent_models
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_member, authenticate_as, editor_access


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

    user = add_user(engine_db)
    project = _add_project(engine_db, user)
    report = create_report(engine_db, editor_access(project, user), "R", "one two")

    def work(old: str, new: str) -> None:
        with new_session() as db2:
            row = db2.get(Report, report.id)
            edit_report(db2, editor_access(row.project, user), row, old, new)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(work, "one", "1"), pool.submit(work, "two", "2")]
        for f in futures:
            f.result()

    engine_db.expire_all()
    assert engine_db.get(Report, report.id).markdown == "1 2"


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


def test_session_view_carries_the_cost_of_its_messages(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    fresh = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    assert fresh["cost"] == {"amount": 0, "currency": "EUR", "unpriced": []}

    session = db.get(AgentSession, uuid.UUID(session_id))
    assert session is not None
    msg = AgentMessage(session_id=session.id, role="assistant", parts={})
    db.add(msg)
    db.commit()
    record_usage(
        db,
        user_id=session.user_id,
        project_id=project.id,
        meter=Meter.LLM,
        resource="m1",
        unit="token",
        quantity=Decimal(1000),
        unit_price=Decimal("2.5"),
        source_kind="message",
        source_id=str(msg.id),
    )
    db.commit()

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert body["cost"] == {"amount": 2500, "currency": "EUR", "unpriced": []}


def test_activate_routes_are_gone(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/activate-agent",
        json={"agent": "assistant"},
    )

    assert r.status_code in (404, 405)


def test_per_message_routes_are_gone(agent_client, db: Session) -> None:
    """The view and the session stream replaced the message list and filter."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    finished = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="complete"
    )
    db.add(finished)
    db.commit()

    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    events = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/events?message={finished.id}"
    )

    assert (listed.status_code, events.status_code) == (405, 404)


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


def test_get_session_returns_own_session(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == session_id
    assert (body["monitors"], body["messages"]) == ([], [])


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

    msg = _session_row(agent_client, session_id)["messages"][0]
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


def _message_spend(db: Session, message: AgentMessage, amount: int) -> None:
    db.add(
        LedgerEntry(
            user_id=_caller(db).id,
            kind=LedgerKind.USAGE,
            meter=Meter.LLM,
            amount=-amount,
            quantity=1,
            source_kind="message",
            source_id=str(message.id),
        )
    )
    db.commit()


def test_message_and_session_carry_cost_and_tokens(agent_client, db: Session) -> None:
    settings_override(billing_exec_cpu_hour_rate=0.5)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, session_id, "assistant", "a", seconds=1)
    second = _seed_reply(db, session_id, "assistant", "b", seconds=2, active=False)
    _seed_reply(db, session_id, "assistant", "c", seconds=3)
    first.input_tokens, first.output_tokens = 10, 5
    second.input_tokens, second.output_tokens = 20, 1
    db.commit()
    _message_spend(db, first, 300)
    _message_spend(db, second, 200)

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    by_text = {m["parts"]["parts"][0]["text"]: m for m in body["messages"]}
    assert (by_text["a"]["cost"], by_text["c"]["cost"]) == (300, None)
    assert body["total_tokens"] == 36
    assert body["cost"]["amount"] == 500


def test_message_cost_is_null_unpriced_but_tokens_remain(
    agent_client, db: Session
) -> None:
    settings_override()
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    reply = _seed_reply(db, session_id, "assistant", "a")
    reply.input_tokens, reply.output_tokens = 4, 6
    db.commit()
    _message_spend(db, reply, 300)

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert body["messages"][0]["cost"] is None
    assert body["total_tokens"] == 10


def test_message_frame_carries_the_turn_cost(agent_client, db: Session) -> None:
    settings_override(billing_exec_cpu_hour_rate=0.5)
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    reply = _seed_reply(db, session_id, "assistant", "a")
    _message_spend(db, reply, 300)

    assert message_frame(db, reply).message.cost == 300


def _listed(agent_client, session_id: str) -> dict[str, dict]:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 200
    return {m["parts"]["parts"][0]["text"]: m for m in r.json()["messages"]}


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
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def _assert_every_route_is_404(agent_client: TestClient, session_id: str) -> None:
    """Every read and write on someone else's session 404s, uniformly."""
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/stream").status_code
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
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    )
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/study").status_code
        == 404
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

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_session_in_a_private_project_stays_hidden(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=False)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_a_stranger_never_sees_another_s_session_in_their_list(
    agent_client, other_user_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)

    assert other_user_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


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


def test_a_created_session_has_no_report_binding(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "c", "project_id": str(project.id)},
    )

    assert res.status_code == 201, res.text
    assert "report_id" not in res.json()
    got = agent_client.get(f"{AGENT_PREFIX}/sessions/{res.json()['id']}")
    assert "report_id" not in got.json()
    assert db.query(Report).count() == 0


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


def test_new_session_has_null_parent_fields(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    view = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()[0]

    for body in (view, listed):
        assert body["parent_session_id"] is None
        assert body["parent_message_id"] is None


def test_session_list_filters_by_parent(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    parent_id = _create_session(agent_client, str(project.id))
    _create_session(agent_client, str(project.id))
    parent = db.get(AgentSession, uuid.UUID(parent_id))
    message = AgentMessage(session_id=parent.id, role="user", parts=[])
    db.add(message)
    db.flush()
    child = AgentSession(
        user_id=parent.user_id,
        project_id=project.id,
        parent_session_id=parent.id,
        parent_message_id=message.id,
    )
    db.add(child)
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={
            "filter_q": f'{{"type":"in","field":"parent","values":["{parent_id}"]}}'
        },
    )

    assert [s["id"] for s in r.json()] == [str(child.id)]
    assert r.json()[0]["parent_session_id"] == parent_id
    assert r.json()[0]["parent_message_id"] == str(message.id)


def _post_with_context(
    agent_client: TestClient, session_id: str, context: dict | None
) -> uuid.UUID:
    body: dict = {"content": "hello"}
    if context is not None:
        body["context"] = context
    r = agent_client.post(f"{AGENT_PREFIX}/sessions/{session_id}/messages", json=body)
    assert r.status_code == 200
    return uuid.UUID(r.json()["message_id"])


def _turn_for(db: Session, message_id: uuid.UUID):
    message = db.get(AgentMessage, message_id)
    assert message is not None
    return build_turn_input(db, message, networks_payload(db, message.session.project))


def _add_report(db: Session, project: Project, name: str, slug: str) -> Report:
    report = Report(project_id=project.id, name=name, slug=slug, markdown="")
    db.add(report)
    db.commit()
    return report


def test_a_message_posted_with_context_stores_it_on_the_prompt_row(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    context = {
        "focused": {"kind": "report", "id": str(uuid.uuid4())},
        "open": [{"kind": "network", "id": "results/base.nc"}],
    }
    message_id = _post_with_context(agent_client, session_id, context)

    db.expire_all()
    reply = db.get(AgentMessage, message_id)
    prompt = db.get(AgentMessage, reply.prompt_id)
    assert prompt.context == context


async def test_the_turn_names_the_focused_report_and_lists_open_tabs(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    focused = _add_report(db, project, "Scenario notes", "scenario-notes")
    other = _add_report(db, project, "Costs", "costs")
    session_id = _create_session(agent_client, str(project.id))
    message_id = _post_with_context(
        agent_client,
        session_id,
        {
            "focused": {"kind": "report", "id": str(focused.id)},
            "open": [
                {"kind": "report", "id": str(focused.id)},
                {"kind": "report", "id": str(other.id)},
                {"kind": "network", "id": "results/base.nc"},
                {"kind": "network", "id": "results/base.nc"},
            ],
        },
    )

    turn = _turn_for(db, message_id)
    assert turn.view.focused_report_id == focused.id
    assert turn.view.line == (
        "On screen: focused report Scenario notes (scenario-notes); "
        "also open: report Costs (costs), network results/base.nc."
    )
    text = await instructions_text(turn_deps(turn, None))
    assert turn.view.line in text


async def test_a_focused_report_of_another_project_is_dropped(
    agent_client, db: Session
) -> None:
    caller = _caller(db)
    project = _add_project(db, caller)
    foreign = _add_report(db, _add_project(db, caller), "Elsewhere", "elsewhere")
    session_id = _create_session(agent_client, str(project.id))
    message_id = _post_with_context(
        agent_client,
        session_id,
        {"focused": {"kind": "report", "id": str(foreign.id)}, "open": []},
    )

    turn = _turn_for(db, message_id)
    assert turn.view.focused_report_id is None
    assert turn.view.line is None
    assert "Elsewhere" not in await instructions_text(turn_deps(turn, None))


async def test_a_message_without_context_renders_no_line(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    message_id = _post_with_context(agent_client, session_id, None)

    turn = _turn_for(db, message_id)
    assert turn.view.line is None
    assert "On screen" not in await instructions_text(turn_deps(turn, None))


def test_a_report_tab_with_a_malformed_id_is_rejected(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={
            "content": "hello",
            "context": {"focused": {"kind": "report", "id": "not-a-uuid"}},
        },
    )

    assert r.status_code == 422


def _post_with_topic(agent_client, project: Project, topic: str | None):
    body = {"name": "chat", "project_id": str(project.id)}
    if topic is not None:
        body["topic"] = topic
    return agent_client.post(f"{AGENT_PREFIX}/sessions/", json=body)


def test_a_session_created_with_a_topic_opens_a_study_with_the_card(
    agent_client, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = _add_project(db, _caller(db))

    r = _post_with_topic(agent_client, project, "alpha")

    assert r.status_code == 201
    assert r.json()["skills"] == ["study"]
    study = db.scalar(
        select(Study).where(Study.session_id == uuid.UUID(r.json()["id"]))
    )
    assert study.specs["topic_card"]["value"] == "alpha"
    assert study.specs["topic_card"]["why"] == (
        "The user picked the Onshore wind expansion topic on the new-chat screen."
    )
    assert set(study.specs["topic_card"]) == {"value", "why"}


def test_a_general_topic_no_model_covers_still_opens_a_study(
    agent_client, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = _add_project(db, _caller(db))

    r = _post_with_topic(agent_client, project, "beta")

    assert r.status_code == 201
    assert r.json()["skills"] == ["study"]


def test_an_unknown_topic_is_422_and_persists_nothing(
    agent_client, db: Session
) -> None:
    topic = "nope"
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = _add_project(db, _caller(db))

    r = _post_with_topic(agent_client, project, topic)

    assert r.status_code == 422
    assert db.scalar(select(func.count()).select_from(AgentSession)) == 0
    assert db.scalar(select(func.count()).select_from(Study)) == 0


def test_a_session_without_a_topic_has_no_study(agent_client, db: Session) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = _add_project(db, _caller(db))

    r = _post_with_topic(agent_client, project, None)

    assert r.status_code == 201
    assert r.json()["skills"] == []
    assert db.scalar(select(func.count()).select_from(Study)) == 0


def _post_blank(agent_client, session_id: str, extra: dict | None = None):
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "  ", **(extra or {})},
    )


def test_a_blank_first_message_on_a_plain_session_is_422(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    assert _post_blank(agent_client, session_id).status_code == 422
    assert db.scalar(select(func.count()).select_from(AgentMessage)) == 0


def test_a_blank_first_message_on_a_topic_session_runs_the_blank_topic_prompt(
    agent_client, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = _add_project(db, _caller(db))
    session_id = _post_with_topic(agent_client, project, "alpha").json()["id"]

    r = _post_blank(agent_client, session_id)

    assert r.status_code == 200
    turn = _turn_for(db, uuid.UUID(r.json()["message_id"]))
    assert turn.prompt == BLANK_TOPIC_PROMPT
    prompt_row = db.get(
        AgentMessage, db.get(AgentMessage, uuid.UUID(r.json()["message_id"])).prompt_id
    )
    assert prompt_row.parts == {"version": 1, "parts": []}


def test_a_blank_second_message_on_a_topic_session_is_422(
    agent_client, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = _add_project(db, _caller(db))
    session_id = _post_with_topic(agent_client, project, "alpha").json()["id"]
    assert _post_blank(agent_client, session_id).status_code == 200
    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    assert _post_blank(agent_client, session_id).status_code == 422


def test_a_skill_in_the_message_body_loads_nothing(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "hello", "skill": "study"},
    )

    assert r.status_code == 200
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()["skills"] == []
    )


def _ask_batch() -> dict:
    return {
        "type": "ask",
        "questions": [
            {
                "kind": "choice",
                "key": "solver",
                "question": "Which solver?",
                "options": [
                    {"value": "highs", "label": "HiGHS"},
                    {"value": "gurobi", "label": "Gurobi"},
                ],
                "id": "q-solver",
            },
            {
                "kind": "number",
                "key": "horizon",
                "question": "How long?",
                "fields": [{"name": "years", "label": "Years"}],
                "id": "q-horizon",
            },
        ],
    }


def _asked_session(agent_client, db: Session, extra: list[dict] | None = None) -> str:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    prompt = _seed_reply(db, session_id, "user", "plan a study", seconds=0)
    reply = _seed_reply(
        db, session_id, "assistant", "A few questions.", prompt_id=prompt.id, seconds=1
    )
    batch = _ask_batch()
    batch["questions"] = [*batch["questions"], *(extra or [])]
    reply.parts = {"version": 1, "parts": [*reply.parts["parts"], batch]}
    db.commit()
    return session_id


def _post_answers(agent_client, session_id: str, answers: list[dict], content=""):
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": content, "answers": answers},
    )


def _full_answers() -> list[dict]:
    return [
        {"question_id": "q-solver", "values": ["highs"]},
        {"question_id": "q-horizon", "values": ["years=25"]},
    ]


def test_answers_persist_one_part_per_question_ahead_of_the_text(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    r = _post_answers(agent_client, session_id, _full_answers(), "thanks")
    assert r.status_code == 200
    user = _session_row(agent_client, session_id)["messages"][-2]
    assert user["parts"]["parts"] == [
        {
            "type": "answer",
            "question_id": "q-solver",
            "key": "solver",
            "values": ["highs"],
            "other": False,
        },
        {
            "type": "answer",
            "question_id": "q-horizon",
            "key": "horizon",
            "values": ["years=25"],
            "other": False,
        },
        {"type": "text", "text": "thanks"},
    ]


def test_blank_content_with_full_answers_stores_no_text_part(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 200
    user = _session_row(agent_client, session_id)["messages"][-2]
    assert [p["type"] for p in user["parts"]["parts"]] == ["answer", "answer"]


@pytest.mark.parametrize(
    "answers",
    [
        [{"question_id": "nope", "values": ["highs"]}],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-solver", "values": ["gurobi"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs", "gurobi"]},
            {"question_id": "q-horizon", "values": ["years=25"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-horizon", "values": ["years=lots"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-horizon", "values": ["days=3"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-horizon", "values": ["years=1", "years=2"]},
        ],
        [{"question_id": "q-solver", "values": ["  "]}],
        [{"question_id": "q-solver", "values": [""]}],
        [],
    ],
)
def test_bad_answers_are_422(agent_client, db: Session, answers: list[dict]) -> None:
    session_id = _asked_session(agent_client, db)
    assert _post_answers(agent_client, session_id, answers).status_code == 422
    assert len(_session_row(agent_client, session_id)["messages"]) == 2


@pytest.mark.parametrize(
    ("question", "values"),
    [
        (
            {
                "kind": "number",
                "key": "target",
                "question": "How much?",
                "id": "q-target",
            },
            ["1", "2"],
        ),
    ],
    ids=["plain-number-many-values"],
)
def test_extra_values_on_number_or_text_questions_are_422(
    agent_client, db: Session, question: dict, values: list[str]
) -> None:
    session_id = _asked_session(agent_client, db, [question])
    answers = [*_full_answers(), {"question_id": question["id"], "values": values}]
    assert _post_answers(agent_client, session_id, answers).status_code == 422
    assert len(_session_row(agent_client, session_id)["messages"]) == 2


def test_answers_without_an_open_batch_are_422(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 422


def test_answers_while_a_turn_runs_conflict(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 200
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 409


def test_plain_text_covers_an_open_batch_with_empty_answers(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "use whatever is cheapest"},
    )
    assert r.status_code == 200
    user = _session_row(agent_client, session_id)["messages"][-2]
    assert [(p["type"], p.get("values")) for p in user["parts"]["parts"]] == [
        ("answer", []),
        ("answer", []),
        ("text", None),
    ]


def test_the_next_prompt_reads_the_answers_as_text(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    r = _post_answers(
        agent_client,
        session_id,
        [{"question_id": "q-solver", "values": ["highs"]}],
        "about ten years",
    )
    assert r.status_code == 200
    turn = _turn_for(db, uuid.UUID(r.json()["message_id"]))
    assert turn.prompt == (
        "Answer to the solver question: highs\n"
        "The horizon question: unanswered\n"
        "In the user's own words: about ten years"
    )


_TEXT_QUESTION = {
    "kind": "text",
    "key": "notes",
    "question": "Anything else?",
    "id": "q-notes",
}
_MULTI_QUESTION = {
    "kind": "choice",
    "key": "carriers",
    "question": "Which carriers?",
    "multiple": True,
    "options": [
        {"value": "wind", "label": "Wind"},
        {"value": "solar", "label": "Solar"},
    ],
    "id": "q-carriers",
}


def _prompt_after(agent_client, db: Session, session_id: str, answers, content=""):
    r = _post_answers(agent_client, session_id, answers, content)
    assert r.status_code == 200
    return _turn_for(db, uuid.UUID(r.json()["message_id"])).prompt


def test_a_text_value_is_accepted(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db, [_TEXT_QUESTION])
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [{"question_id": "q-notes", "values": ["keep it cheap"]}],
    )
    assert "Answer to the notes question: keep it cheap" in prompt


def test_two_text_answers_render_as_two_lines(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db, [_TEXT_QUESTION])
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [
            {"question_id": "q-solver", "values": ["my own solver"]},
            {"question_id": "q-notes", "values": ["keep it cheap"]},
        ],
    )
    assert prompt.splitlines() == [
        "Answer to the solver question (other): my own solver",
        "The horizon question: unanswered",
        "Answer to the notes question: keep it cheap",
    ]


def test_an_other_on_a_choice_is_stored_and_rendered(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db, [_MULTI_QUESTION])
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [
            {"question_id": "q-solver", "values": ["cbc"]},
            {"question_id": "q-carriers", "values": ["hydro", "wind"]},
        ],
    )
    assert "Answer to the solver question (other): cbc" in prompt
    assert (
        "Answer to the carriers question: wind\n"
        "Answer to the carriers question (other): hydro"
    ) in prompt
    user = _session_row(agent_client, session_id)["messages"][-2]
    stored = {p["key"]: p for p in user["parts"]["parts"] if p["type"] == "answer"}
    assert stored["solver"]["other"] is True
    assert stored["carriers"]["other"] is True
    assert stored["carriers"]["values"] == ["wind", "hydro"]
    assert stored["horizon"]["other"] is False


def test_two_non_option_strings_on_a_multiple_choice_are_422(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db, [_MULTI_QUESTION])
    r = _post_answers(
        agent_client,
        session_id,
        [{"question_id": "q-carriers", "values": ["hydro", "coal"]}],
    )
    assert r.status_code == 422


def test_all_empty_answers_with_blank_content_are_422(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    r = _post_answers(
        agent_client, session_id, [{"question_id": "q-solver", "values": []}], "  "
    )
    assert r.status_code == 422
    assert "answer at least one question" in r.text


def test_a_partial_batch_renders_unanswered_lines(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    prompt = _prompt_after(
        agent_client, db, session_id, [{"question_id": "q-solver", "values": ["highs"]}]
    )
    assert prompt == (
        "Answer to the solver question: highs\nThe horizon question: unanswered"
    )


def test_composer_text_is_its_own_line_under_no_key(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [{"question_id": "q-solver", "values": ["highs"]}],
        "also cheap",
    )
    assert prompt.splitlines()[-1] == "In the user's own words: also cheap"
    assert "also cheap" not in "\n".join(prompt.splitlines()[:-1])


def _ask_reply(
    db: Session, session_id: str, prompt_id: uuid.UUID, *, seconds: int
) -> AgentMessage:
    reply = _seed_reply(
        db, session_id, "assistant", "which one?", prompt_id=prompt_id, seconds=seconds
    )
    reply.parts = {
        "version": 1,
        "parts": [
            {"type": "text", "text": "which one?"},
            {
                "type": "ask",
                "questions": [
                    {"kind": "text", "key": "k", "question": "q?", "id": "q1"}
                ],
            },
        ],
    }
    db.commit()
    return reply


def _fork(agent_client, session_id: str, message_id: uuid.UUID):
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/fork",
        json={"message_id": str(message_id)},
    )


def _forked_rows(db: Session, body: dict) -> list[AgentMessage]:
    db.expire_all()
    return list(
        db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == uuid.UUID(body["session"]["id"]))
            .order_by(AgentMessage.created_at)
        )
    )


def test_fork_at_a_complete_reply_copies_the_thread_up_to_it(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    old = _seed_reply(
        db, sid, "assistant", "old", prompt_id=first.id, active=False, seconds=1
    )
    reply = _seed_reply(
        db, sid, "assistant", f"in {project.id}", prompt_id=first.id, seconds=2
    )
    second = _seed_reply(db, sid, "user", "two", seconds=3)
    _seed_reply(db, sid, "assistant", "later", prompt_id=second.id, seconds=4)

    r = _fork(agent_client, sid, reply.id)

    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"session", "project", "message_id"}
    assert body["message_id"] is None
    assert body["project"]["id"] != str(project.id)
    assert body["session"]["parent_session_id"] == sid
    assert body["session"]["parent_message_id"] == str(reply.id)
    assert body["session"]["project_id"] == body["project"]["id"]
    rows = _forked_rows(db, body)
    assert [m.role for m in rows] == ["user", "assistant"]
    assert old.id not in {m.id for m in rows}
    assert rows[1].prompt_id == rows[0].id
    assert rows[1].active
    assert rows[1].parts["parts"][0]["text"] == f"in {body['project']['id']}"
    forked = db.get(Project, uuid.UUID(body["project"]["id"]))
    assert forked.forked_from_id == project.id
    listed = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={"filter_q": f'{{"type":"in","field":"parent","values":["{sid}"]}}'},
    )
    assert [s["id"] for s in listed.json()] == [body["session"]["id"]]


def test_fork_at_an_ask_card_leaves_the_batch_open(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    ask = _ask_reply(db, sid, first.id, seconds=1)
    answer = _seed_reply(db, sid, "user", "my answer", seconds=2)
    _seed_reply(db, sid, "assistant", "done", prompt_id=answer.id, seconds=3)

    r = _fork(agent_client, sid, ask.id)

    assert r.status_code == 201
    rows = _forked_rows(db, r.json())
    assert [m.role for m in rows] == ["user", "assistant"]
    branch = db.get(AgentSession, uuid.UUID(r.json()["session"]["id"]))
    assert open_batch(branch, last_reply(branch)) is not None


def test_fork_at_a_user_message_queues_a_reply(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)
    second = _seed_reply(db, sid, "user", "two", seconds=2)
    _seed_reply(db, sid, "assistant", "b", prompt_id=second.id, seconds=3)

    r = _fork(agent_client, sid, second.id)

    assert r.status_code == 201
    body = r.json()
    rows = _forked_rows(db, body)
    assert [(m.role, m.status) for m in rows] == [
        ("user", MessageStatus.COMPLETE),
        ("assistant", MessageStatus.COMPLETE),
        ("user", MessageStatus.COMPLETE),
        ("assistant", MessageStatus.QUEUED),
    ]
    assert body["message_id"] == str(rows[3].id)
    assert rows[3].prompt_id == rows[2].id


def test_fork_refusals(agent_client, db: Session, other_user_client) -> None:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    done = _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)
    event = _seed_reply(db, sid, "event", "ev", seconds=2)
    second = _seed_reply(db, sid, "user", "two", seconds=3)
    streaming = _seed_reply(
        db, sid, "assistant", "b", prompt_id=second.id, status="streaming", seconds=4
    )

    assert _fork(agent_client, sid, event.id).status_code == 422
    assert _fork(agent_client, sid, streaming.id).status_code == 422
    assert _fork(agent_client, sid, uuid.uuid4()).status_code == 404
    open_turn = _fork(agent_client, sid, done.id)
    assert open_turn.status_code == 409
    assert open_turn.json()["detail"] == "A turn is already running in this session"
    assert _fork(other_user_client, sid, done.id).status_code == 404


def test_a_chart_written_in_the_branch_is_absent_from_the_parent(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    reply = _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)
    db.add(
        BoardEntry(
            project_id=project.id,
            scope_kind="network",
            scope_id="n",
            position=0,
            origin=EntryOrigin.ADDED,
        )
    )
    db.commit()

    body = _fork(agent_client, sid, reply.id).json()
    branch_id = uuid.UUID(body["project"]["id"])
    assert (
        db.scalar(
            select(func.count())
            .select_from(BoardEntry)
            .where(BoardEntry.project_id == branch_id)
        )
        == 1
    )
    db.add(
        BoardEntry(
            project_id=branch_id,
            scope_kind="network",
            scope_id="n",
            position=1,
            origin=EntryOrigin.ADDED,
        )
    )
    db.commit()

    counts = {
        pid: db.scalar(
            select(func.count())
            .select_from(BoardEntry)
            .where(BoardEntry.project_id == pid)
        )
        for pid in (project.id, branch_id)
    }
    assert counts == {project.id: 1, branch_id: 2}


def test_fork_relinks_board_entries_to_the_copied_messages(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    reply = _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)
    second = _seed_reply(db, sid, "user", "two", seconds=2)
    later = _seed_reply(db, sid, "assistant", "b", prompt_id=second.id, seconds=3)
    for position, message in enumerate((reply, later)):
        db.add(
            BoardEntry(
                project_id=project.id,
                scope_kind="network",
                scope_id="n",
                position=position,
                origin=EntryOrigin.ADDED,
                message_id=message.id,
            )
        )
    db.commit()

    r = _fork(agent_client, sid, reply.id)

    assert r.status_code == 201
    body = r.json()
    kept_reply = _forked_rows(db, body)[1]
    entries = db.scalars(
        select(BoardEntry)
        .where(BoardEntry.project_id == uuid.UUID(body["project"]["id"]))
        .order_by(BoardEntry.position)
    ).all()
    assert [e.message_id for e in entries] == [kept_reply.id, None]
