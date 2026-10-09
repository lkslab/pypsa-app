"""HTTP-seam tests for feedback: message rating (PUT/DELETE), general reports
(POST), the admin listing (GET), and rating hydration on the messages list.
"""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.feedback import router as feedback_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Feedback,
    Project,
    ProjectRole,
    User,
)
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.db import enable_sqlite_fk_cascades
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

CONTEXT = {
    "route": "/chat",
    "app_version": "2026.9.0",
    "mode": "server",
    "user_agent": "pytest",
    "session_id": None,
}


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (feedback_router, API_V1_PREFIX),
        (admin_router, "/admin"),
        mode="server",
    )


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_session(
    db: Session, project: Project, user: User, name: str = "chat"
) -> AgentSession:
    session = AgentSession(user_id=user.id, project_id=project.id, name=name)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def add_message(
    db: Session,
    session: AgentSession,
    *,
    role: str = "assistant",
    status: str = "complete",
    parts: dict | None = None,
) -> AgentMessage:
    message = AgentMessage(
        session_id=session.id, role=role, parts=parts or {}, status=status
    )
    db.add(message)
    db.commit()
    db.refresh(message)
    return message


def feedback_url(session_id: uuid.UUID, message_id: uuid.UUID) -> str:
    return f"{AGENT_PREFIX}/sessions/{session_id}/messages/{message_id}/feedback"


# --- PUT (rate) ----------------------------------------------------------


def test_put_on_complete_assistant_message_stores_one_row_with_a_snapshot(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    add_message(db, session, role="user", parts={"text": "hi"})
    assistant = add_message(db, session, role="assistant", parts={"text": "hello"})

    res = client.put(feedback_url(session.id, assistant.id), json={"rating": 1})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rating"] == 1
    assert body["message_id"] == str(assistant.id)
    with new_session() as fresh:
        [row] = list(fresh.scalars(select(Feedback)))
        assert row.snapshot["messages"][-1]["parts"]["text"] == "hello"


def test_second_put_with_the_other_rating_flips_the_same_row(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    assistant = add_message(db, session)
    url = feedback_url(session.id, assistant.id)

    first = client.put(url, json={"rating": 1})
    second = client.put(url, json={"rating": -1})

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["rating"] == -1
    with new_session() as fresh:
        assert fresh.scalar(select(func.count()).select_from(Feedback)) == 1


def test_put_on_a_streaming_message_is_422(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    streaming = add_message(db, session, status="streaming")

    res = client.put(feedback_url(session.id, streaming.id), json={"rating": 1})

    assert res.status_code == 422


def test_put_on_a_user_message_is_422(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    user_msg = add_message(db, session, role="user")

    res = client.put(feedback_url(session.id, user_msg.id), json={"rating": 1})

    assert res.status_code == 422


def test_put_on_a_message_in_another_users_session_is_404(
    client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    session = add_session(db, add_project(db, owner), owner)
    assistant = add_message(db, session)
    stranger = add_user(db)
    authenticate_as(client.app, stranger)

    res = client.put(feedback_url(session.id, assistant.id), json={"rating": 1})

    assert res.status_code == 404


def test_body_with_user_id_is_422(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    assistant = add_message(db, session)

    res = client.put(
        feedback_url(session.id, assistant.id),
        json={"rating": 1, "user_id": str(uuid.uuid4())},
    )

    assert res.status_code == 422


def test_body_with_an_extra_key_is_422(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    assistant = add_message(db, session)

    res = client.put(
        feedback_url(session.id, assistant.id),
        json={"rating": 1, "bogus": "nope"},
    )

    assert res.status_code == 422


def test_an_unknown_tag_is_422(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    assistant = add_message(db, session)

    res = client.put(
        feedback_url(session.id, assistant.id),
        json={"rating": 1, "tags": ["bogus"]},
    )

    assert res.status_code == 422


# --- DELETE (clear) --------------------------------------------------------


def test_delete_removes_the_row_and_a_second_delete_is_still_204(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    assistant = add_message(db, session)
    url = feedback_url(session.id, assistant.id)
    client.put(url, json={"rating": 1})

    first = client.delete(url)
    second = client.delete(url)

    assert first.status_code == 204
    assert second.status_code == 204
    with new_session() as fresh:
        assert fresh.scalar(select(func.count()).select_from(Feedback)) == 0


def test_delete_for_a_message_of_another_session_of_the_same_caller_is_404(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    project = add_project(db, user)
    other_session = add_session(db, project, user, name="other")
    other_message = add_message(db, other_session)
    unrelated_session = add_session(db, project, user, name="mine")

    res = client.delete(feedback_url(unrelated_session.id, other_message.id))

    assert res.status_code == 404


def test_deleting_the_session_keeps_the_row_with_message_id_null(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    assistant = add_message(db, session)
    put_res = client.put(feedback_url(session.id, assistant.id), json={"rating": 1})
    feedback_id = uuid.UUID(put_res.json()["id"])
    session_id = session.id

    enable_sqlite_fk_cascades(db)

    res = client.delete(f"{AGENT_PREFIX}/sessions/{session_id}")

    assert res.status_code == 204
    with new_session() as fresh:
        row = fresh.get(Feedback, feedback_id)
        assert row is not None
        assert row.message_id is None
        assert row.snapshot is not None


def test_deleting_the_user_removes_the_feedback_rows(
    client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    rater = add_user(db)
    add_member(db, project, rater, ProjectRole.EDITOR)
    session = add_session(db, project, rater)
    assistant = add_message(db, session)
    authenticate_as(client.app, rater)
    client.put(feedback_url(session.id, assistant.id), json={"rating": 1})
    rater_id = rater.id

    enable_sqlite_fk_cascades(db)

    admin = admin_user(db)
    users_service.delete_user(db, db.get(User, rater_id), actor=admin)

    with new_session() as fresh:
        count = fresh.scalar(
            select(func.count())
            .select_from(Feedback)
            .where(Feedback.user_id == rater_id)
        )
        assert count == 0


# --- GET messages, hydrated rating -----------------------------------------


def test_get_messages_carries_rating_on_the_rated_message_and_null_elsewhere(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    session = add_session(db, add_project(db, user), user)
    other = add_message(db, session, role="user", parts={"text": "hi"})
    assistant = add_message(db, session, role="assistant", parts={"text": "hello"})
    client.put(feedback_url(session.id, assistant.id), json={"rating": -1})

    res = client.get(f"{AGENT_PREFIX}/sessions/{session.id}/messages")

    assert res.status_code == 200
    by_id = {m["id"]: m["rating"] for m in res.json()}
    assert by_id[str(assistant.id)] == -1
    assert by_id[str(other.id)] is None


# --- POST /feedback (general reports) --------------------------------------


def test_post_feedback_stores_kind_comment_and_context_under_the_caller(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)

    res = client.post(
        f"{API_V1_PREFIX}/feedback",
        json={"kind": "bug", "comment": "it broke", "context": CONTEXT},
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["kind"] == "bug"
    assert body["comment"] == "it broke"
    assert body["context"] == CONTEXT
    assert body["user_id"] == str(user.id)


def test_post_feedback_with_kind_rating_is_rejected(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)

    res = client.post(
        f"{API_V1_PREFIX}/feedback",
        json={"kind": "rating", "comment": "x", "context": CONTEXT},
    )

    assert res.status_code == 422


# --- GET /admin/feedback ----------------------------------------------------


def test_admin_get_feedback_is_403_for_a_member(
    client: TestClient, db: Session
) -> None:
    authenticate_as(client.app, add_user(db))

    res = client.get("/admin/feedback")

    assert res.status_code == 403


def test_admin_get_feedback_filters_by_kind(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    client.post(
        f"{API_V1_PREFIX}/feedback",
        json={"kind": "bug", "comment": "b", "context": CONTEXT},
    )
    client.post(
        f"{API_V1_PREFIX}/feedback",
        json={"kind": "idea", "comment": "i", "context": CONTEXT},
    )
    authenticate_as(client.app, admin_user(db))

    res = client.get(
        "/admin/feedback",
        params={"filter_q": '{"type": "in", "field": "kind", "values": ["bug"]}'},
    )

    assert res.status_code == 200
    assert [row["kind"] for row in res.json()["data"]] == ["bug"]


def test_admin_get_feedback_honours_after(client: TestClient, db: Session) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    client.post(
        f"{API_V1_PREFIX}/feedback",
        json={"kind": "bug", "comment": "before", "context": CONTEXT},
    )
    cutoff = datetime.now(UTC)
    client.post(
        f"{API_V1_PREFIX}/feedback",
        json={"kind": "idea", "comment": "after", "context": CONTEXT},
    )
    authenticate_as(client.app, admin_user(db))

    res = client.get("/admin/feedback", params={"after": cutoff.isoformat()})

    assert res.status_code == 200
    assert [row["comment"] for row in res.json()["data"]] == ["after"]


def test_admin_get_feedback_pages_with_offset_and_limit(
    client: TestClient, db: Session
) -> None:
    user = add_user(db)
    authenticate_as(client.app, user)
    for i in range(3):
        client.post(
            f"{API_V1_PREFIX}/feedback",
            json={"kind": "bug", "comment": f"c{i}", "context": CONTEXT},
        )
    authenticate_as(client.app, admin_user(db))

    res = client.get("/admin/feedback", params={"offset": 1, "limit": 1})

    assert res.status_code == 200
    body = res.json()
    assert body["meta"] == {"total": 3, "offset": 1, "limit": 1, "count": 1}
