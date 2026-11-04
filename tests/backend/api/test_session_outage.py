"""A session store outage is a 503, not a 500 and not a silent sign-out.

This was broken for the least visible reason: the handler caught the builtin
ConnectionError, and redis-py raises its own unrelated class of the same name.
The first test fails against the builtin spelling, which is the point of it.
"""

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from pypsa_app.backend.auth import authenticate
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.errors import UnavailableError
from tests.helpers.settings import settings_override


class BrokenStore:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def get_user_id(self, session_id: str) -> None:
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [
        RedisConnectionError("connection refused"),
        RedisTimeoutError("timed out"),
        OSError("socket died"),
    ],
    ids=["redis-connection-error", "redis-timeout", "os-error"],
)
def test_store_outage_is_503(exc: Exception) -> None:
    settings_override(mode="server")
    session_module.store.install(BrokenStore(exc))

    with pytest.raises(UnavailableError) as raised:
        authenticate.resolve_current_user(None, "some-session-id")  # type: ignore[arg-type]

    assert raised.value.status_code == 503


def test_redis_connection_error_is_not_the_builtin() -> None:
    """The reason the handler was dead. Guards against reverting to the builtin."""
    assert not issubclass(RedisConnectionError, ConnectionError)
    assert not issubclass(RedisConnectionError, OSError)


def test_expired_session_is_not_an_outage() -> None:
    """A store that answers "no such session" signs the caller out, quietly."""

    class EmptyStore:
        def get_user_id(self, session_id: str) -> None:
            return None

    settings_override(mode="server")
    session_module.store.install(EmptyStore())

    assert authenticate.resolve_current_user(None, "expired") is None  # type: ignore[arg-type]


def test_fake_session_store_is_what_the_app_resolves(fake_session_store) -> None:
    from pypsa_app.backend.api import cookies

    assert cookies.get_session_store() is fake_session_store
    assert authenticate.get_session_store() is fake_session_store
