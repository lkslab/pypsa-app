"""Run one slice of the suite: `PYPSA_APP_TEST_SHARD=i/n` keeps a stable 1/n.

A CRC of the node id assigns items, so a slice does not shift when other tests change.
Items of one xdist group hash by the group name instead, so the group stays in one
slice: its members may share state across tests. As in xdist, the group name is the
sorted, `_`-joined names of all an item's `xdist_group` markers.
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


def _shard_key(item: pytest.Item) -> str:
    # Same merge as pytest-xdist (xdist/remote.py): all markers, sorted, `_`-joined.
    names = {
        mark.args[0] if mark.args else mark.kwargs.get("name", "default")
        for mark in item.iter_markers("xdist_group")
    }
    if not names:
        return item.nodeid
    return f"xdist_group:{'_'.join(sorted(names))}"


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
        bucket = zlib.crc32(_shard_key(item).encode()) % n
        (kept if bucket == i - 1 else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept
