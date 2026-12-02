"""The bind step: what a definition names, and the one version that keys its render."""

from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.charts.bind import (
    bind,
    bind_all,
    materialize,
    materialize_now,
)
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.workdir.manifest import MANIFEST_FILE, replace_source
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.backend.workdir.record import record_version
from runner.control import APP_DIR
from runner.mirrorfiles import MirrorEntry
from tests.support.memo_cache import MemoCache, installed_memo_cache
from tests.support.networks import add_record_network, tiny
from tests.support.workdir import link_cached_output, put_file

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def memo() -> Iterator[MemoCache]:
    with installed_memo_cache() as memo:
        yield memo


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _combined(*pairs: tuple[str, str]) -> str:
    return hashlib.sha256(json.dumps([list(p) for p in pairs]).encode()).hexdigest()


def _grid(*files_: str, window: str | None = None) -> Any:
    query: dict[str, Any] = {}
    if window is not None:
        query["window"] = {"file": window}
    return parse_definition({"source": "grid", "query": query, "files": list(files_)})


def _statistics(*networks: str) -> Any:
    return parse_definition(
        {
            "source": "statistics",
            "form": "stacked_bar",
            "query": {"metric": "capex"},
            "networks": list(networks),
        }
    )


def test_a_present_file_is_keyed_by_its_manifest_hash(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"abc")
    entry = MirrorEntry(
        path="a.csv", kind="file", size=3, mtime=0.0, hash="f" * 64, link_target=None
    )
    replace_source(project_dir(project), "slurm", None, [entry], NOW)

    bound = bind(db, project, _grid("a.csv"))

    assert bound.binds == "files"
    assert bound.paths == ("a.csv",)
    assert bound.version == _combined(("a.csv", "f" * 64))


def test_a_present_file_without_a_manifest_hash_is_hashed_once(
    store_env, memo: MemoCache
) -> None:
    db, _user, project = store_env
    local = put_file(project, "a.csv", b"abc")

    bound = bind(db, project, _grid("a.csv"))

    assert bound.version == _combined(("a.csv", _sha(b"abc")))
    [key] = memo.store
    stat = local.stat()
    assert key == f"filehash:{local}:{stat.st_size}:{stat.st_mtime_ns}"
    memo.store[key] = "0" * 64  # a hit skips hashing
    assert bind(db, project, _grid("a.csv")).version == _combined(("a.csv", "0" * 64))


def test_a_store_linked_file_is_keyed_by_its_digest_name_without_reading(
    store_env, tmp_path: Path, memo: MemoCache
) -> None:
    db, _user, project = store_env
    source = tmp_path / "src.bin"
    source.write_bytes(b"x")
    store = content_store()
    digest = store.put(source)
    link_cached_output(project, "a.nc", store.local_path(digest))

    assert bind(db, project, _grid("a.nc")).version == _combined(("a.nc", digest))
    assert memo.store == {}  # a hash read of the bytes would have been memoised


def test_a_remote_and_a_missing_file_are_keyed_by_their_state(door) -> None:
    from tests.support.door import index_remote

    db, project, fake = door
    asyncio.run(index_remote(db, project, fake, {"far.nc": b"x" * 9}))

    remote = bind(db, project, _grid("far.nc"))
    missing = bind(db, project, _grid("gone.nc"))

    assert remote.version == _combined(("far.nc", "remote"))
    assert missing.version == _combined(("gone.nc", "missing"))


def test_changed_bytes_give_a_new_version(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"one")
    before = bind(db, project, _grid("a.csv")).version
    put_file(project, "a.csv", b"two!")

    assert bind(db, project, _grid("a.csv")).version != before


def test_the_window_file_joins_the_paths_once(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.nc", b"a")
    put_file(project, "eu.geojson", b"b")

    framed = bind(db, project, _grid("a.nc", window="./eu.geojson"))
    same = bind(db, project, _grid("a.nc", window="./a.nc"))

    assert framed.paths == ("a.nc", "eu.geojson")
    assert same.paths == ("a.nc",)


def test_two_geometry_files_bind_in_order(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "inputs/regions.geojson", b"a")
    put_file(project, "inputs/costs.csv", b"b")
    join = {"file": "./inputs/costs.csv", "on": "n", "value": "v"}
    definition = parse_definition(
        {
            "source": "geometry",
            "query": {"join": join},
            "files": ["inputs/regions.geojson", "./inputs/costs.csv"],
        }
    )

    assert bind(db, project, definition).paths == (
        "inputs/regions.geojson",
        "inputs/costs.csv",
    )


def test_a_record_is_keyed_by_its_record_version(store_env) -> None:
    db, _user, project = store_env
    rel = add_record_network(project, "networks/a.record", tiny())

    bound = bind(db, project, _statistics(rel))

    version = record_version(project_dir(project) / rel)
    assert bound.binds == "records"
    assert bound.paths == (rel,)
    assert bound.version == _combined((rel, version))
    assert bound.locals == {}


def test_a_missing_network_is_a_404(store_env) -> None:
    db, _user, project = store_env
    with pytest.raises(NotFoundError, match=r"Network nope\.record not found"):
        bind(db, project, _statistics("nope.record"))


def test_a_network_named_twice_is_a_422(store_env) -> None:
    db, _user, project = store_env
    rel = add_record_network(project, "networks/a.record", tiny())
    with pytest.raises(UnprocessableError, match="duplicate network"):
        bind(db, project, _statistics(rel, f"./{rel}"))


def test_bind_all_matches_bind_and_reads_the_manifest_once(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"abc")
    put_file(project, "b.csv", b"de")
    rel = add_record_network(project, "networks/a.record", tiny())
    definitions = [
        _grid("a.csv"),
        _grid("b.csv"),
        _grid("gone.nc"),
        _statistics(rel),
        _statistics("nope.record"),
    ]
    one_by_one = [bind(db, project, d) for d in definitions[:4]]
    reads = _manifest_reads(monkeypatch, project)

    batched = bind_all(db, project, definitions)

    assert batched == [*one_by_one, None]
    assert len(reads) <= 2


def test_bind_all_skips_the_manifest_without_files(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = store_env
    rel = add_record_network(project, "networks/a.record", tiny())
    reads = _manifest_reads(monkeypatch, project)

    [bound] = bind_all(db, project, [_statistics(rel)])

    assert bound is not None
    assert bound.binds == "records"
    assert reads == []


def _manifest_reads(monkeypatch: pytest.MonkeyPatch, project: Any) -> list[Path]:
    """Every read of the project's files manifest from here on."""
    manifest = project_dir(project) / APP_DIR / MANIFEST_FILE
    reads: list[Path] = []
    real = pathlib.Path.read_text

    def counted(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == manifest:
            reads.append(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", counted)
    return reads


def test_materialize_hands_present_files_by_path(store_env) -> None:
    db, _user, project = store_env
    local = put_file(project, "a.csv", b"abc")
    bound = bind(db, project, _grid("a.csv"))

    done = asyncio.run(materialize(db, project, bound))

    assert done.locals == {"a.csv": local}
    assert done.version == bound.version


def test_materialize_now_refuses_a_file_bound_definition(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"abc")
    bound = bind(db, project, _grid("a.csv"))

    with pytest.raises(UnprocessableError, match="file-bound"):
        materialize_now(project, bound)


def test_materialize_on_records_resolves_the_record_dirs(store_env) -> None:
    db, _user, project = store_env
    rel = add_record_network(project, "networks/a.record", tiny())
    bound = bind(db, project, _statistics(rel))

    done = asyncio.run(materialize(db, project, bound))

    assert done.locals == {rel: project_dir(project) / rel}
    assert done.version == bound.version
