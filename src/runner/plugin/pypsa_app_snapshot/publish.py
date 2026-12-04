"""Publish a workdir as the next snapshot version."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import gitbundle
from .client import FileRow, Header, part_hashes, put_part
from .walk import STATE_DIR, hash_file, walk

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from .client import Snapshot, SnapshotStore


@dataclass(frozen=True)
class Producer:
    """What caused a snapshot, recorded on its header."""

    cause: str
    run_id: str | None = None
    message_id: str | None = None
    pinned_ref: str | None = None
    origin_url: str | None = None


@dataclass(frozen=True)
class PublishResult:
    version: int | None
    written: bool
    uploaded: int
    merged: bool = False


def _key(f: FileRow) -> tuple[object, ...]:
    return (f.path, f.hash, f.size, f.mtime_ns, f.mode)


def _bundle(workdir: Path, digest: str) -> tuple[str, int, Path]:
    """The bundle of the current refs as `(hash, size, path)`, reusing the last one."""
    state = workdir / STATE_DIR
    path, meta = state / "bundle.git", state / "bundle.json"
    try:
        saved = json.loads(meta.read_text())
        if saved["refs_digest"] == digest and path.is_file():
            return saved["hash"], saved["size"], path
    except (OSError, ValueError, KeyError):
        pass
    gitbundle.create_bundle(workdir, path)
    bundle_hash, size = hash_file(path), path.stat().st_size
    meta.write_text(
        json.dumps({"refs_digest": digest, "hash": bundle_hash, "size": size})
    )
    return bundle_hash, size, path


def upload_blob(store: SnapshotStore, digest: str, size: int, source: Path) -> bool:
    """Make the store hold the blob, True when bytes were sent."""
    upload = store.request_upload(digest, size)
    if upload.state == "present":
        return False
    if upload.state == "single":
        assert upload.url is not None  # noqa: S101
        put_part(upload.url, source, 0, size, digest)
        store.complete_upload(digest, size, None)
        return True
    assert upload.part_size is not None  # noqa: S101
    parts = part_hashes(source, upload.part_size)
    hashes = [h for h, _n in parts]
    urls = store.request_parts(digest, size, hashes)
    offset = 0
    for (part_hash, length), url in zip(parts, urls, strict=True):
        if url is not None:
            put_part(url, source, offset, length, part_hash)
        offset += length
    store.complete_upload(digest, size, hashes)
    return True


def publish(
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    base: Snapshot | None,
    producer: Producer,
    exclude: Sequence[str] = (),
) -> PublishResult:
    """Propose the tree from `base` and let the store merge it, or send nothing when
    the tree equals `base`."""
    walked = walk(workdir, tier, exclude=exclude)
    digest = gitbundle.refs_digest(workdir)
    bundle = _bundle(workdir, digest) if digest else None
    files = [FileRow(w.path, w.hash, w.size, w.mtime_ns, w.mode) for w in walked]
    if (
        base is not None
        and base.header.refs_digest == digest
        and {_key(f) for f in base.files} == {_key(f) for f in files}
    ):
        return PublishResult(base.header.version, written=False, uploaded=0)

    blobs = {w.hash: (w.size, w.source) for w in walked}
    if bundle:
        blobs[bundle[0]] = (bundle[1], bundle[2])
    uploaded = sum(
        upload_blob(store, digest_, size, source)
        for digest_, (size, source) in sorted(blobs.items())
    )
    header = Header(
        version=None,
        base_version=0 if base is None else base.header.version or 0,
        bundle_hash=bundle[0] if bundle else None,
        refs_digest=digest,
        origin_url=producer.origin_url or gitbundle.origin_url(workdir),
        pinned_ref=producer.pinned_ref,
        run_id=producer.run_id,
        message_id=producer.message_id,
        cause=producer.cause,
    )
    published, written, merged = store.publish(header, files)
    return PublishResult(published, written, uploaded, merged)
