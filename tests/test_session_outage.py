"""A session store outage is a 503, not a 500 and not a silent sign-out.

This was broken for the least visible reason: the handler caught the builtin
ConnectionError, and redis-py raises its own unrelated class of the same name.
The first test fails against the builtin spelling, which is the point of it.
"""

from types import SimpleNamespace

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from pypsa_app.backend.auth import authenticate
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.settings import SESSION_COOKIE_NAME


class FakeRequest:
    """Just the surface resolve_current_user reads.

    Including `state`, which Starlette always sets — the code reads it without
    a hasattr guard because a real Request cannot be missing it.
    """

    def __init__(self, cookies: dict[str, str]) -> None:
        self.cookies = cookies
        self.headers: dict[str, str] = {}
        self.state = SimpleNamespace()


class BrokenStore:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def get_user_id(self, session_id: str) -> None:
        raise self.exc


@pytest.fixture
def signed_in_request() -> FakeRequest:
    return FakeRequest({SESSION_COOKIE_NAME: "some-session-id"})


@pytest.mark.parametrize(
    "exc",
    [
        RedisConnectionError("connection refused"),
        RedisTimeoutError("timed out"),
        OSError("socket died"),
    ],
    ids=["redis-connection-error", "redis-timeout", "os-error"],
)
def test_store_outage_is_503(
    exc: Exception, signed_in_request: FakeRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    monkeypatch.setattr(authenticate, "get_session_store", lambda: BrokenStore(exc))

    with pytest.raises(UnavailableError) as raised:
        authenticate.resolve_current_user(signed_in_request, db=None)

    assert raised.value.status_code == 503


def test_redis_connection_error_is_not_the_builtin() -> None:
    """The reason the handler was dead. Guards against reverting to the builtin."""
    assert not issubclass(RedisConnectionError, ConnectionError)
    assert not issubclass(RedisConnectionError, OSError)


def test_expired_session_is_not_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    """A store that answers "no such session" signs the caller out, quietly."""

    class EmptyStore:
        def get_user_id(self, session_id: str) -> None:
            return None

    monkeypatch.setattr(authenticate, "get_auth_disabled_user", lambda: None)
    monkeypatch.setattr(authenticate, "get_session_store", lambda: EmptyStore())

    request = FakeRequest({SESSION_COOKIE_NAME: "expired"})
    assert authenticate.resolve_current_user(request, db=None) is None
