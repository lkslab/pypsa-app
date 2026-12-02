"""`DirectoryStore`: content-addressed files keyed by SHA-256."""

from __future__ import annotations

import hashlib
import stat
import threading
from typing import TYPE_CHECKING

import pytest

from runner.contentstore import (
    BUSY,
    DirectoryStore,
    Fill,
    is_digest,
    stream_digest,
)

if TYPE_CHECKING:
    from pathlib import Path

# sha256(b"hello"), from the standard test vector.
HELLO = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"


@pytest.fixture
def store(tmp_path: Path) -> DirectoryStore:
    return DirectoryStore(tmp_path / "store")


def _src(tmp_path: Path, data: bytes = b"hello") -> Path:
    p = tmp_path / "src.bin"
    p.write_bytes(data)
    return p


def test_put_returns_sha256_and_object_is_read_only(store, tmp_path):
    digest = store.put(_src(tmp_path))

    assert digest == HELLO
    path = store.local_path(digest)
    assert path == store.root / "objects" / "2c" / HELLO
    assert stat.S_IMODE(path.stat().st_mode) == 0o444


def test_size_local_path_and_open_round_trip(store, tmp_path):
    digest = store.put(_src(tmp_path, b"hello world"))

    assert store.size(digest) == 11
    assert store.local_path(digest).read_bytes() == b"hello world"
    with store.open(digest) as f:
        assert f.read() == b"hello world"
    assert store.size(HELLO) is None


def test_holds_is_has_for_the_directory_store(store, tmp_path):
    assert not store.holds(HELLO)
    store.put(_src(tmp_path))
    assert store.holds(HELLO)


def test_crashed_put_does_not_make_has_true(store, tmp_path):
    objects = store.root / "objects"
    objects.mkdir(parents=True)
    (objects / ".put-x.tmp").write_bytes(b"partial")

    assert not store.has(HELLO)
    assert store.put(_src(tmp_path)) == HELLO
    assert store.has(HELLO)


def test_second_put_is_a_no_op_and_move_drops_source(store, tmp_path):
    store.put(_src(tmp_path))
    before = store.local_path(HELLO).stat().st_ino

    again = _src(tmp_path)
    assert store.put(again, move=True) == HELLO

    assert not again.exists()
    assert store.local_path(HELLO).stat().st_ino == before


def test_move_puts_the_source_into_the_store(store, tmp_path):
    src = _src(tmp_path)
    store.put(src, move=True)

    assert not src.exists()
    assert store.has(HELLO)


def test_tmp_dir_is_under_root(store):
    assert store.tmp_dir() == store.root / "tmp"


def test_begin_blocks_until_fill_closes_then_returns_none(store, tmp_path):
    results: list[object] = []
    started = threading.Event()

    fill = store.begin(HELLO)
    assert fill is not None

    def second() -> None:
        started.set()
        results.append(store.begin(HELLO))

    with fill:
        t = threading.Thread(target=second)
        t.start()
        started.wait(5)
        t.join(0.3)
        assert t.is_alive()
        store.put(_src(tmp_path))
    t.join(5)

    assert results == [None]


def test_begin_returns_fill_when_object_missing_and_releases(store):
    with store.begin(HELLO):
        pass
    assert not (store.root / "objects" / HELLO[:2] / f"{HELLO}.partial").exists()
    again = store.begin(HELLO)
    assert again is not None
    again.__exit__(None, None, None)


@pytest.mark.parametrize(
    "bad", ["", "xyz", "../" + "a" * 61, HELLO.upper(), HELLO[:-1]]
)
def test_bad_digest_is_refused(store, bad):
    assert not is_digest(bad)
    for call in (store.has, store.open, store.local_path, store.size, store.begin):
        with pytest.raises(ValueError, match="digest"):
            call(bad)


def test_is_digest_accepts_sha256_hex():
    assert is_digest(HELLO)
    assert hashlib.sha256(b"hello").hexdigest() == HELLO


def test_begin_without_waiting_answers_busy_while_another_holds_the_claim(store):
    with store.begin(HELLO):
        assert store.begin(HELLO, wait=False) is BUSY
    again = store.begin(HELLO, wait=False)
    assert isinstance(again, Fill)
    again.close()


def test_stream_digest_matches_sha256_across_chunks(tmp_path: Path) -> None:
    data = b"x" * ((1 << 20) * 2 + 7)
    with _src(tmp_path, data).open("rb") as f:
        assert stream_digest(f) == hashlib.sha256(data).hexdigest()


def test_stream_digest_passes_bytes_to_sink_unchanged(tmp_path: Path) -> None:
    data = bytes(range(256)) * 9000
    got = bytearray()
    with _src(tmp_path, data).open("rb") as f:
        digest = stream_digest(f, got.extend)
    assert bytes(got) == data
    assert digest == hashlib.sha256(data).hexdigest()


def test_put_copy_stores_same_bytes_and_digest(
    store: DirectoryStore, tmp_path: Path
) -> None:
    data = b"payload" * 1000
    digest = store.put(_src(tmp_path, data))
    assert digest == hashlib.sha256(data).hexdigest()
    assert store.local_path(digest).read_bytes() == data
