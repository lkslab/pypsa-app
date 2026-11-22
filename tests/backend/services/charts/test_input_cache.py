"""The content-hash cache of file-bound charts: hashing, memo and cache keys."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.schemas.charts import ChartPayload, TableData
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.cache import cached_file_payload
from pypsa_app.backend.services.charts.inputs.resolve import (
    InputFile,
    content_hash,
)
from pypsa_app.backend.workdir.manifest import replace_source
from pypsa_app.backend.workdir.paths import project_dir
from runner.mirrorfiles import MirrorEntry
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PROJECT: Any = SimpleNamespace(path="/nonexistent", id="p")


class MemoCache:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.gets: list[str] = []

    def get(self, key: str) -> Any:
        self.gets.append(key)
        return self.store.get(key)

    def set(self, key: str, value: Any, ttl: int) -> bool:
        self.store[key] = value
        return True


@pytest.fixture(autouse=True)
def memo() -> Iterator[MemoCache]:
    memo = MemoCache()
    cache_module.service.install(memo)  # type: ignore[arg-type]
    cache.lru.current()._store.clear()
    yield memo
    cache_module.service.reset()


def _payload(tag: str) -> ChartPayload:
    data = TableData(columns=["a"], rows=[[tag]], encoding={"x": "a"})
    return ChartPayload(data=data, unit="", notes=[], carriers={}, title=None)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_same_bytes_hit_the_cache_and_changed_bytes_miss(tmp_path: Path) -> None:
    local = tmp_path / "a.csv"
    local.write_bytes(b"one")
    calls: list[str] = []

    def compute(tag: str) -> Any:
        def run() -> ChartPayload:
            calls.append(tag)
            return _payload(tag)

        return run

    def file() -> InputFile:
        return InputFile("a.csv", local, content_hash(PROJECT, "a.csv", local))

    dump = {"source": "table"}
    cached_file_payload(dump, [file()], compute("first"))
    cached_file_payload(dump, [file()], compute("again"))
    local.write_bytes(b"changed")
    cached_file_payload(dump, [file()], compute("changed"))

    assert calls == ["first", "changed"]


def test_a_store_linked_file_is_hashed_from_its_digest_without_reading(
    tmp_path: Path,
) -> None:
    digest = _sha(b"x")
    local = tmp_path / digest
    local.write_bytes(b"other")  # the name is trusted, so the bytes are never hashed

    assert content_hash(PROJECT, "a.nc", local) == digest


def test_a_manifest_hash_is_used_when_the_size_matches(store_env) -> None:
    _db, _user, project = store_env
    local = put_file(project, "a.csv", b"abc")
    entry = MirrorEntry(
        path="a.csv",
        kind="file",
        size=3,
        mtime=0.0,
        hash="f" * 64,
        link_target=None,
    )
    replace_source(project_dir(project), "slurm", None, [entry], NOW)
    assert content_hash(project, "a.csv", local) == "f" * 64

    local.write_bytes(b"abcd")  # size differs, so the manifest is stale
    assert content_hash(project, "a.csv", local) == _sha(b"abcd")


def test_a_fresh_file_hash_is_memoised(tmp_path: Path, memo: MemoCache) -> None:
    local = tmp_path / "a.csv"
    local.write_bytes(b"abc")

    assert content_hash(PROJECT, "a.csv", local) == _sha(b"abc")
    [key] = memo.store
    stat = local.stat()
    assert key == f"filehash:{local}:{stat.st_size}:{stat.st_mtime_ns}"

    memo.store[key] = "0" * 64  # a hit skips hashing
    assert content_hash(PROJECT, "a.csv", local) == "0" * 64
