"""An in-memory stand-in for the app cache service."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from pypsa_app.backend import cache as cache_module

if TYPE_CHECKING:
    from collections.abc import Iterator


class MemoCache:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.store.get(key)

    def set(self, key: str, value: Any, ttl: int) -> bool:
        self.store[key] = value
        return True


@contextmanager
def installed_memo_cache() -> Iterator[MemoCache]:
    """Install a fresh `MemoCache` as the cache service, reset it on exit."""
    memo = MemoCache()
    cache_module.service.install(memo)  # type: ignore[arg-type]
    try:
        yield memo
    finally:
        cache_module.service.reset()
