"""The process-wide cache of opened records behind `open_record`.

A record's views are expensive to build and immutable once written, so one
`RecordViews` is shared by every reader of a record. The key carries the
manifest's mtime, so a record rewritten in place is a plain miss and the old
entry ages out. An entry evicted while a reader still holds it is closed by
the last release, never under it.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats.reader import RecordReader
    from recordstats.views import RecordViews

_Key = tuple["Path", int | None]


@dataclass
class _Entry:
    views: RecordViews
    users: int = 0
    evicted: bool = False


def _stamp(path: Path) -> int | None:
    try:
        return (path / "manifest.json").stat().st_mtime_ns
    except OSError:
        return None


class RecordCache:
    """An LRU of `RecordViews` keyed by record path and manifest stamp."""

    def __init__(self, capacity: int = 8) -> None:
        self._capacity = capacity
        self._entries: OrderedDict[_Key, _Entry] = OrderedDict()
        self._lock = threading.Lock()
        self.misses = 0

    def open(self, path: Path) -> RecordReader:
        """A reader on the record at `path`, its views shared with other readers."""
        # Deferred so sizing the cache at startup never loads the engine.
        from recordstats.reader import RecordReader  # noqa: PLC0415
        from recordstats.record import open_datarecord  # noqa: PLC0415
        from recordstats.views import RecordViews  # noqa: PLC0415

        key = (path.resolve(), _stamp(path))
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = _Entry(RecordViews(open_datarecord(path)))
                self.misses += 1
                self._entries[key] = entry
                self._trim()
            else:
                self._entries.move_to_end(key)
            entry.users += 1
            return self._reader(entry, RecordReader)

    def set_capacity(self, capacity: int) -> None:
        """Resize the cache, evicting from the least recently used end."""
        with self._lock:
            self._capacity = capacity
            self._trim()

    def clear(self) -> None:
        """Evict every entry, a busy one closing when its last reader does."""
        with self._lock:
            while self._entries:
                self._evict(self._entries.popitem(last=False)[1])

    def _reader(self, entry: _Entry, reader: type[RecordReader]) -> RecordReader:
        try:
            return reader(entry.views, lambda: self._release(entry))
        except BaseException:
            entry.users -= 1
            raise

    def _trim(self) -> None:
        while len(self._entries) > self._capacity:
            self._evict(self._entries.popitem(last=False)[1])

    @staticmethod
    def _evict(entry: _Entry) -> None:
        entry.evicted = True
        if entry.users == 0:
            entry.views.con.close()

    def _release(self, entry: _Entry) -> None:
        with self._lock:
            entry.users -= 1
            if entry.evicted and entry.users == 0:
                entry.views.con.close()


_CACHE = RecordCache()


def open_record(path: Path) -> RecordReader:
    """A reader on the record at `path`, through the process cache."""
    return _CACHE.open(path)


def record_cache_misses() -> int:
    """How many opens the process cache has served by building the views."""
    return _CACHE.misses


def set_cache_capacity(capacity: int) -> None:
    """Resize the process cache."""
    _CACHE.set_capacity(capacity)


def clear_record_cache() -> None:
    """Evict every cached record."""
    _CACHE.clear()
