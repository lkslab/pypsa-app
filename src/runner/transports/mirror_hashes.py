"""Which tier serves a mirror file's hash: blob, pointer, memo, then `sha256sum`."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING

from runner.contentstore import is_digest

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True)
class Memo:
    """One memoised hash with the size and mtime it was taken at."""

    size: str
    mtime: str
    digest: str


def parse_memo(text: str) -> dict[str, Memo]:
    memo: dict[str, Memo] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and is_digest(parts[3]):  # noqa: PLR2004 path, size, mtime, hash
            memo[parts[0]] = Memo(parts[1], parts[2], parts[3])
    return memo


def render_memo(memo: dict[str, Memo]) -> str:
    return "".join(
        f"{key}\t{m.size}\t{m.mtime}\t{m.digest}\n"
        for key, m in sorted(memo.items())
        if "\t" not in key and "\n" not in key
    )


@dataclass
class Listed:
    """One `find` record before it becomes a `MirrorEntry`."""

    path: str
    kind: str
    size: str
    mtime: str
    link_target: str | None = None


def cache_rel(
    rec: Listed, mirror: str, cache_root: str, dir_links: dict[str, str]
) -> str | None:
    """`rec`'s path inside the output cache, or None when it resolves elsewhere.

    A link resolves by its own target, any other file by its nearest symlinked
    ancestor directory in the listing.
    """
    if rec.link_target is not None:
        base, target, rest = rec.path, rec.link_target, ""
    else:
        base = posixpath.dirname(rec.path)
        while base and base not in dir_links:
            base = posixpath.dirname(base)
        if not base:
            return None
        target, rest = dir_links[base], rec.path[len(base) + 1 :]
    resolved = posixpath.normpath(
        posixpath.join(mirror, posixpath.dirname(base), target, rest)
    )
    return (
        resolved.removeprefix(cache_root) if resolved.startswith(cache_root) else None
    )


def blob_digest(rec: Listed, mirror: str, objects_root: str) -> str | None:
    """The hash `rec` links to as `<objects_root>/<aa>/<hash>`, else None.

    The listed size is the blob's own, so the link's name is its content hash.
    """
    if rec.link_target is None or not rec.size.isdigit():
        return None
    resolved = posixpath.normpath(
        posixpath.join(mirror, posixpath.dirname(rec.path), rec.link_target)
    )
    shard_dir, digest = posixpath.split(resolved)
    parent, shard = posixpath.split(shard_dir)
    if parent != objects_root or not is_digest(digest) or shard != digest[:2]:
        return None
    return digest


def parse_pointers(stdout: str) -> dict[str, tuple[str, int]]:
    """Hash and size by cache path from `path\\0content\\0` pairs, bad ones dropped."""
    fields = stdout.split("\0")
    pointers: dict[str, tuple[str, int]] = {}
    for path, content in zip(fields[0:-1:2], fields[1::2], strict=False):
        digest, _, size = content.strip().partition(" ")
        if is_digest(digest) and size.isdigit():
            pointers[path.removeprefix("./")] = (digest, int(size))
    return pointers


@dataclass(frozen=True)
class Settled:
    """What a `HashResolution` ends in: hashes by path and the memo texts to write."""

    hashes: dict[str, str]
    own_memo: str
    cache_memo: str


class HashResolution:
    """The hash tiers of one mirror's files, driven in three steps around the I/O.

    `pointers_wanted`, then `to_hash` with the pointers read, then `settle` with the
    fresh digests. A record served by one tier never reaches a later one. Records
    under the output cache are memoised by cache path in the shared memo, the rest
    by mirror path in the per-workdir memo.
    """

    def __init__(
        self,
        files: Sequence[Listed],
        dir_links: Mapping[str, str],
        *,
        mirror: str,
        cache_root: str,
        objects_root: str,
        own: dict[str, Memo],
        cache: dict[str, Memo],
    ) -> None:
        self._own, self._cache = dict(own), dict(cache)
        self._found = {
            rec.path: digest
            for rec in files
            if (digest := blob_digest(rec, mirror, objects_root)) is not None
        }
        self._files = [rec for rec in files if rec.path not in self._found]
        links = dict(dir_links)
        self._rels: dict[str, str] = {}
        for rec in self._files:
            rel = cache_rel(rec, mirror, cache_root, links)
            if rel is not None:
                self._rels[rec.path] = rel
        self._rest: list[Listed] = []
        self._todo: list[Listed] = []
        self._step = 0

    def _advance(self, step: int, name: str) -> None:
        if self._step != step:
            msg = f"HashResolution.{name} called out of order"
            raise RuntimeError(msg)
        self._step += 1

    def _memo_of(self, rec: Listed) -> tuple[dict[str, Memo], str]:
        rel = self._rels.get(rec.path)
        return (self._own, rec.path) if rel is None else (self._cache, rel)

    def _memo_hit(self, rec: Listed) -> str | None:
        memo, key = self._memo_of(rec)
        hit = memo.get(key)
        if hit is not None and (hit.size, hit.mtime) == (rec.size, rec.mtime):
            return hit.digest
        return None

    def pointers_wanted(self) -> set[str]:
        """The cache paths whose dedup pointers could serve a record."""
        self._advance(0, "pointers_wanted")
        return set(self._rels.values())

    def to_hash(self, pointers: Mapping[str, tuple[str, int]]) -> list[Listed]:
        """The records left for `sha256sum`, one per memo key, in listing order."""
        self._advance(1, "to_hash")
        for rec in self._files:
            pointer = pointers.get(self._rels.get(rec.path, ""))
            if pointer is not None and str(pointer[1]) == rec.size:
                self._found[rec.path] = pointer[0]
        self._rest = [rec for rec in self._files if rec.path not in self._found]
        todo: dict[tuple[bool, str], Listed] = {}
        for rec in self._rest:
            if (digest := self._memo_hit(rec)) is not None:
                self._found[rec.path] = digest
            else:
                memo, key = self._memo_of(rec)
                todo.setdefault((memo is self._cache, key), rec)
        self._todo = list(todo.values())
        return list(self._todo)

    def settle(self, digests: Mapping[str, str]) -> Settled:
        """Memoise the arrived `digests`, then serve every record from the memos.

        A record whose key got no digest stays hashless.
        """
        self._advance(2, "settle")
        for rec in self._todo:
            if (digest := digests.get(rec.path)) is not None:
                memo, key = self._memo_of(rec)
                memo[key] = Memo(rec.size, rec.mtime, digest)
        for rec in self._rest:
            if (digest := self._memo_hit(rec)) is not None:
                self._found[rec.path] = digest
        current = {rec.path for rec in self._files}
        return Settled(
            hashes=dict(self._found),
            own_memo=render_memo({k: m for k, m in self._own.items() if k in current}),
            cache_memo=render_memo(self._cache),
        )
