"""`SessionStore` behaves the same over `FakeRedis` as over a real server.

The case set runs over a `fake` leg and a `real` leg; the real leg needs
`TEST_REDIS_URL` and skips without it.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
import redis

from pypsa_app.backend.auth.session import SessionStore
from tests.support.fakes.redis import FakeRedis
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator

TTL = 1000


@dataclass
class Leg:
    store: SessionStore
    client: Any
    users: list[uuid.UUID] = field(default_factory=list)

    def user(self) -> uuid.UUID:
        user_id = uuid.uuid4()
        self.users.append(user_id)
        return user_id


def _store_over(client: Any) -> SessionStore:
    store = SessionStore.__new__(SessionStore)
    store.redis_client = client
    return store


@pytest.fixture(params=["fake", "real"])
def leg(request: pytest.FixtureRequest) -> Iterator[Leg]:
    settings_override(mode="server", session_ttl=TTL)
    if request.param == "fake":
        client = FakeRedis()
        yield Leg(_store_over(client), client)
        return
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL is not set")
    client = redis.Redis.from_url(url, decode_responses=True)
    leg = Leg(_store_over(client), client)
    try:
        yield leg
    finally:
        for user_id in leg.users:
            index = f"user_sessions:{user_id}"
            for session_id in client.smembers(index):
                client.delete(f"session:{session_id}")
            client.delete(index)
        client.close()


def test_a_created_session_resolves_to_its_user(leg: Leg) -> None:
    user_id = leg.user()

    session_id = leg.store.create_session(user_id)

    assert leg.store.get_user_id(session_id) == user_id


def test_an_unknown_session_resolves_to_none(leg: Leg) -> None:
    assert leg.store.get_user_id("no-such-session") is None


def test_a_new_session_carries_the_full_ttl(leg: Leg) -> None:
    session_id = leg.store.create_session(leg.user())

    assert TTL - 10 <= leg.client.ttl(f"session:{session_id}") <= TTL


def test_delete_session_reports_whether_it_was_there(leg: Leg) -> None:
    user_id = leg.user()
    session_id = leg.store.create_session(user_id)

    assert leg.store.delete_session(session_id) is True
    assert leg.store.delete_session(session_id) is False
    assert leg.store.get_user_id(session_id) is None
    assert session_id not in leg.client.smembers(f"user_sessions:{user_id}")


def test_delete_user_sessions_keeps_the_excepted_one(leg: Leg) -> None:
    user_id = leg.user()
    keep = leg.store.create_session(user_id)
    drop = leg.store.create_session(user_id)
    other = leg.store.create_session(leg.user())

    assert leg.store.delete_user_sessions(user_id, except_session_id=keep) == 1
    assert leg.store.get_user_id(keep) == user_id
    assert leg.store.get_user_id(drop) is None
    assert leg.store.get_user_id(other) is not None


def test_touch_slides_a_session_past_its_half_life(leg: Leg) -> None:
    session_id = leg.store.create_session(leg.user())
    leg.client.expire(f"session:{session_id}", TTL // 2 - 100)

    leg.store.touch(session_id)

    assert TTL - 10 <= leg.client.ttl(f"session:{session_id}") <= TTL


def test_touch_leaves_a_fresh_session_alone(leg: Leg) -> None:
    session_id = leg.store.create_session(leg.user())
    leg.client.expire(f"session:{session_id}", TTL // 2 + 100)

    leg.store.touch(session_id)

    assert TTL // 2 + 90 <= leg.client.ttl(f"session:{session_id}") <= TTL // 2 + 100


def test_touch_of_an_unknown_session_creates_nothing(leg: Leg) -> None:
    leg.store.touch("no-such-session")

    assert leg.client.ttl("session:no-such-session") == -2
