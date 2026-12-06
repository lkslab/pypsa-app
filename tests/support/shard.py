"""Run one slice of the suite: `PYPSA_APP_TEST_SHARD=i/n` keeps a stable 1/n.

A CRC of the node id assigns items, so a slice does not shift when other tests change.
"""

import os
import zlib

import pytest

__all__ = ["parse_shard", "pytest_collection_modifyitems"]

_ENV = "PYPSA_APP_TEST_SHARD"


def parse_shard(spec: str | None) -> tuple[int, int] | None:
    """`(i, n)` for a spec `i/n` with 1 <= i <= n, None for unset or empty."""
    if not spec:
        return None
    index, slash, count = spec.partition("/")
    try:
        if not slash:
            raise ValueError(spec)
        i, n = int(index), int(count)
    except ValueError:
        i = n = 0
    if not 1 <= i <= n:
        raise pytest.UsageError(f"{_ENV}={spec!r} must be i/n with 1 <= i <= n")
    return i, n


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    shard = parse_shard(os.environ.get(_ENV))
    if shard is None:
        return
    i, n = shard
    kept: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        bucket = zlib.crc32(item.nodeid.encode()) % n
        (kept if bucket == i - 1 else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept
