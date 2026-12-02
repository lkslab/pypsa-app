"""Publishing a workdir through the store routes."""

from __future__ import annotations

import hashlib
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot.client import SnapshotConflict
from runner.plugin.pypsa_app_snapshot.publish import Producer, publish

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot.client import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi

PRODUCER = Producer(cause="write")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)


def test_publish_uploads_only_missing_blobs_then_the_next_version(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "dir/b.txt", b"beta")
    api.blobs[sha(b"alpha")] = b"alpha"

    first = publish(workdir, tier, store, base=None, producer=PRODUCER)
    assert (first.version, first.written, first.uploaded) == (1, True, 1)
    assert api.blobs[sha(b"beta")] == b"beta"

    put(workdir, "dir/c.txt", b"gamma")
    base = store.snapshot(None)
    assert base is not None
    second = publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert (second.version, second.written, second.uploaded) == (2, True, 1)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.version == 2
    assert {f.path: f.hash for f in current.files} == {
        "a.txt": sha(b"alpha"),
        "dir/b.txt": sha(b"beta"),
        "dir/c.txt": sha(b"gamma"),
    }
    assert len(api.snapshots[store.project_id]) == 2


def test_an_unchanged_tree_publishes_nothing(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    api.requests.clear()

    again = publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert (again.version, again.written, again.uploaded) == (1, False, 0)
    assert api.requests == []


def test_a_chunked_blob_is_uploaded_in_parts(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    data = b"0123456789abcdefghij"  # 20 bytes over 8-byte parts
    put(workdir, "big.bin", data)

    publish(workdir, tier, store, base=None, producer=PRODUCER)
    assert sha(data) in api.chunks
    assert api.blob_bytes(sha(data)) == data


def test_a_taken_version_is_a_conflict(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    put(workdir, "a.txt", b"another")
    with pytest.raises(SnapshotConflict):
        publish(workdir, tier, store, base=None, producer=PRODUCER)


def git(workdir: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=workdir,
        check=True,
        capture_output=True,
    )


def test_git_history_is_bundled_and_the_bundle_reused(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    git(workdir, "init", "-q", "-b", "main")
    put(workdir, "a.txt", b"alpha")
    git(workdir, "add", "a.txt")
    git(workdir, "commit", "-qm", "init")
    git(workdir, "update-ref", "refs/pypsa-app/anchor", "HEAD")

    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    assert base is not None
    assert base.header.bundle_hash is not None
    assert api.blob_size(base.header.bundle_hash)
    assert base.header.refs_digest is not None
    assert not any(f.path.startswith(".git/") for f in base.files)

    kept = workdir / ".pypsa-app/state/bundle.git"
    before = kept.stat().st_ino
    put(workdir, "b.txt", b"beta")
    publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert kept.stat().st_ino == before
    again = store.snapshot(None)
    assert again is not None
    assert (again.header.version, again.header.bundle_hash) == (
        2,
        base.header.bundle_hash,
    )
