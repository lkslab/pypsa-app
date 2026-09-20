"""A Redis outage degrades the cache instead of failing the request.

The DummyCacheService fallback only covers a Redis that was already gone at
construction. redis.from_url just builds a lazy pool, so a server that dies
later leaves a live CacheService whose calls raise. Coverage here is
CacheService's get/set/ping degrading to a miss/failure/False instead of
raising, so a caller like the plot render cache stays uncached rather than
500ing.
"""

from unittest.mock import Mock

import pytest
import redis

from pypsa_app.backend.cache import CacheService, DummyCacheService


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
