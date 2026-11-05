"""`FakeRedis` answers the redis-py subset `SessionStore` and the OIDC flow store
call the way a real server does.

The case set runs over a `fake` leg and a `real` leg; the real leg needs
`TEST_REDIS_URL` and skips without it.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
import redis

from tests.support.fakes.redis import FakeRedis

if TYPE_CHECKING:
    from collections.abc import Iterator


@dataclass
class Leg:
    client: Any
    prefix: str

    def key(self, name: str) -> str:
        return f"{self.prefix}{name}"


@pytest.fixture(params=["fake", "real"])
def leg(request: pytest.FixtureRequest) -> Iterator[Leg]:
    prefix = f"test-fakes-redis:{uuid.uuid4().hex}:"
    if request.param == "fake":
        yield Leg(FakeRedis(), prefix)
        return
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL is not set")
    client = redis.Redis.from_url(url, decode_responses=True)
    try:
        yield Leg(client, prefix)
    finally:
        for key in client.scan_iter(match=f"{prefix}*"):
            client.delete(key)
        client.close()


def test_setex_then_get(leg: Leg) -> None:
    leg.client.setex(leg.key("a"), 1000, "v")

    assert leg.client.get(leg.key("a")) == "v"


def test_get_of_a_missing_key_is_none(leg: Leg) -> None:
    assert leg.client.get(leg.key("missing")) is None


def test_getdel_returns_the_value_once(leg: Leg) -> None:
    leg.client.setex(leg.key("a"), 1000, "v")

    assert leg.client.getdel(leg.key("a")) == "v"
    assert leg.client.getdel(leg.key("a")) is None
    assert leg.client.get(leg.key("a")) is None


def test_delete_counts_the_keys_it_removed(leg: Leg) -> None:
    leg.client.setex(leg.key("a"), 1000, "v")

    assert leg.client.delete(leg.key("a")) == 1
    assert leg.client.delete(leg.key("a")) == 0
    assert leg.client.get(leg.key("a")) is None


def test_delete_removes_a_set(leg: Leg) -> None:
    leg.client.sadd(leg.key("s"), "m")

    assert leg.client.delete(leg.key("s")) == 1
    assert leg.client.smembers(leg.key("s")) == set()


def test_ttl_reads_what_setex_set(leg: Leg) -> None:
    leg.client.setex(leg.key("a"), 1000, "v")

    assert 990 <= leg.client.ttl(leg.key("a")) <= 1000


def test_ttl_of_a_missing_key_is_minus_two(leg: Leg) -> None:
    assert leg.client.ttl(leg.key("missing")) == -2


def test_ttl_of_a_key_without_expiry_is_minus_one(leg: Leg) -> None:
    leg.client.sadd(leg.key("s"), "m")

    assert leg.client.ttl(leg.key("s")) == -1


def test_expire_resets_the_remaining_ttl(leg: Leg) -> None:
    leg.client.setex(leg.key("a"), 10, "v")

    assert leg.client.expire(leg.key("a"), 1000) is True
    assert 990 <= leg.client.ttl(leg.key("a")) <= 1000
    assert leg.client.get(leg.key("a")) == "v"


def test_expire_of_a_missing_key_is_false(leg: Leg) -> None:
    assert leg.client.expire(leg.key("missing"), 1000) is False
    assert leg.client.ttl(leg.key("missing")) == -2


def test_ttl_is_gone_once_the_key_is_deleted(leg: Leg) -> None:
    leg.client.setex(leg.key("a"), 1000, "v")
    leg.client.delete(leg.key("a"))

    assert leg.client.ttl(leg.key("a")) == -2


def test_set_add_members_remove(leg: Leg) -> None:
    assert leg.client.sadd(leg.key("s"), "a") == 1
    assert leg.client.sadd(leg.key("s"), "a") == 0
    leg.client.sadd(leg.key("s"), "b")

    assert leg.client.smembers(leg.key("s")) == {"a", "b"}
    assert leg.client.srem(leg.key("s"), "a") == 1
    assert leg.client.srem(leg.key("s"), "a") == 0
    assert leg.client.smembers(leg.key("s")) == {"b"}


def test_smembers_of_a_missing_key_is_empty(leg: Leg) -> None:
    assert leg.client.smembers(leg.key("missing")) == set()


def test_removing_the_last_member_drops_the_set(leg: Leg) -> None:
    leg.client.sadd(leg.key("s"), "a")
    leg.client.srem(leg.key("s"), "a")

    assert leg.client.ttl(leg.key("s")) == -2


# --- fake-only test hooks ---------------------------------------------------


def test_ttl_is_exact_and_not_clock_driven() -> None:
    fake = FakeRedis()
    fake.setex("a", 1000, "v")

    assert fake.ttl("a") == 1000


def test_expire_now_drops_the_key() -> None:
    fake = FakeRedis()
    fake.setex("a", 1000, "v")

    fake.expire_now("a")

    assert fake.get("a") is None
    assert fake.ttl("a") == -2


def test_expire_calls_records_every_expire() -> None:
    fake = FakeRedis()
    fake.setex("a", 1000, "v")

    fake.expire("a", 500)
    fake.expire("missing", 7)

    assert fake.expire_calls == [("a", 500), ("missing", 7)]
