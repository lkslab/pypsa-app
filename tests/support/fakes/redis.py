"""In-memory stand-in for the redis-py subset `SessionStore` and the OIDC flow
store call, so neither needs a Redis server."""

from __future__ import annotations


class FakeRedis:
    """String keys and sets with a per-key remaining TTL.

    `setex` and `expire` set the remaining TTL and `ttl` reads it back; the clock
    never drives it, so a test that needs an expired key calls `expire_now`.
    `ttl` follows Redis: -2 for a missing key, -1 for a key without expiry.
    `expire_calls` records every `expire`, hit or miss.
    """

    def __init__(self) -> None:
        self._kv: dict[str, str] = {}
        self._sets: dict[str, set[str]] = {}
        self._ttls: dict[str, int] = {}
        self.expire_calls: list[tuple[str, int]] = []

    def _exists(self, key: str) -> bool:
        return key in self._kv or key in self._sets

    def _drop(self, key: str) -> bool:
        self._ttls.pop(key, None)
        had_kv = self._kv.pop(key, None) is not None
        had_set = self._sets.pop(key, None) is not None
        return had_kv or had_set

    def setex(self, key: str, ttl: int, value: str) -> bool:
        self._drop(key)
        self._kv[key] = value
        self._ttls[key] = ttl
        return True

    def get(self, key: str) -> str | None:
        return self._kv.get(key)

    def getdel(self, key: str) -> str | None:
        value = self._kv.get(key)
        if value is not None:
            self._drop(key)
        return value

    def delete(self, *keys: str) -> int:
        return sum(self._drop(key) for key in keys)

    def ttl(self, key: str) -> int:
        if not self._exists(key):
            return -2
        return self._ttls.get(key, -1)

    def expire(self, key: str, ttl: int) -> bool:
        self.expire_calls.append((key, ttl))
        if not self._exists(key):
            return False
        self._ttls[key] = ttl
        return True

    def sadd(self, key: str, *members: str) -> int:
        current = self._sets.setdefault(key, set())
        added = set(members) - current
        current.update(added)
        return len(added)

    def smembers(self, key: str) -> set[str]:
        return set(self._sets.get(key, set()))

    def srem(self, key: str, *members: str) -> int:
        current = self._sets.get(key)
        if current is None:
            return 0
        removed = current & set(members)
        current -= removed
        if not current:
            self._drop(key)
        return len(removed)

    def expire_now(self, key: str) -> None:
        """Simulate the key's TTL having elapsed."""
        self._drop(key)
