"""A Redis outage degrades the cache instead of failing the request.

redis.from_url just builds a lazy pool, so a server that dies after
construction leaves a live CacheService whose calls raise. Coverage here is
CacheService's get/set/ping degrading to a miss/failure/False instead of
raising, so a caller like the plot render cache stays uncached rather than
500ing.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import redis

from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.cache import CacheProbe, CacheService, DummyCacheService
from tests.helpers.settings import settings_override


@pytest.fixture
def broken_cache() -> CacheService:
    """A CacheService whose server has gone away since it was constructed."""
    service = CacheService.__new__(CacheService)
    service.redis_client = Mock()
    outage = redis.exceptions.ConnectionError("connection refused")
    service.redis_client.get.side_effect = outage
    service.redis_client.setex.side_effect = outage
    service.redis_client.ping.side_effect = outage
    return service


def test_a_read_during_an_outage_is_a_miss(broken_cache: CacheService) -> None:
    assert broken_cache.get("plot:abc") is None


def test_a_write_during_an_outage_reports_failure(broken_cache: CacheService) -> None:
    assert broken_cache.set("plot:abc", {"data": 1}, ttl=60) is False


def test_ping_answers_false_rather_than_raising(broken_cache: CacheService) -> None:
    """Every caller uses this to decide whether to degrade."""
    assert broken_cache.ping() is False


def test_the_two_cache_implementations_agree_on_ping(
    broken_cache: CacheService,
) -> None:
    """One contract: False means do not rely on me."""
    assert DummyCacheService.__new__(DummyCacheService).ping() is False
    assert broken_cache.ping() is False


async def test_cache_probe_reports_memory_in_local_mode() -> None:
    settings_override(mode="local")

    assert CacheProbe.name == "cache"
    assert await CacheProbe().check() == {"status": "healthy", "detail": "memory"}


@pytest.mark.parametrize(
    ("ping", "expected"),
    [(True, "healthy"), (False, "unhealthy")],
)
async def test_cache_probe_reports_redis_ping(
    monkeypatch: pytest.MonkeyPatch, *, ping: bool, expected: str
) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
    )
    monkeypatch.setattr(
        cache_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: ping)
    )

    assert await CacheProbe().check() == {"status": expected, "detail": "redis"}


@pytest.fixture
def fresh_cache_service():
    cache_module.get_cache_service.cache_clear()
    yield cache_module.get_cache_service
    cache_module.get_cache_service.cache_clear()


def test_get_cache_service_is_a_no_op_when_redis_is_disabled(
    fresh_cache_service,
) -> None:
    settings_override(mode="local")

    assert isinstance(fresh_cache_service(), DummyCacheService)


def test_get_cache_service_is_redis_backed_when_redis_is_enabled(
    fresh_cache_service,
) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
    )

    assert isinstance(fresh_cache_service(), CacheService)
