"""The cluster-side steps around a run: materialise, propose and deliver.

`propose` writes `<control>/proposal.json` and the new blobs into the tier with no
network call. `deliver` sends them to the hub, and the proposal file stays
until that succeeds as the pending marker.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sys
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from . import gitbundle
from .client import FileRow, Header, Snapshot
from .materialise import materialise
from .publish import upload_blob
from .rules import matches_any
from .walk import STATE_DIR, hash_file, tier_object, walk

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from .client import SnapshotStore

PROPOSAL = "proposal.json"
DELIVERED = "delivered.json"
_MARKER = STATE_DIR / "snapshot.json"
_BASE = STATE_DIR / "base.json"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def materialise_site(
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    lazy: Sequence[str] = (),
    jobs: int = 8,
) -> int:
    """Bring `workdir` to the project's current snapshot and return its version, 0
    when there is none."""
    snapshot = store.snapshot(None)
    if snapshot is None:
        _write_json(workdir / _MARKER, {"version": 0})
        (workdir / _BASE).unlink(missing_ok=True)
        return 0

    def progress(done: int, total: int) -> None:
        print(f"materialise: fetched {done}/{total}", flush=True)  # noqa: T201

    materialise(
        snapshot,
        workdir,
        tier,
        store,
        progress=progress,
        jobs=jobs,
        lazy=lambda r: matches_any(r.path, lazy),
        prune="known",
    )
    _write_json(
        workdir / _BASE,
        {
            "header": asdict(snapshot.header),
            "files": [asdict(f) for f in snapshot.files],
        },
    )
    return snapshot.header.version or 0


def _base(workdir: Path) -> Snapshot | None:
    """The snapshot materialise started from, None when the marker says 0 or no
    snapshot was saved."""
    marker = _read_json(workdir / _MARKER)
    saved = _read_json(workdir / _BASE)
    if not marker or not marker["version"] or saved is None:
        return None
    header = Header(**saved["header"])
    if header.version != marker["version"]:
        return None
    return Snapshot(header, [FileRow(**f) for f in saved["files"]])


def _into_tier(source: Path, dest: Path) -> None:
    """Hardlink `source` to `dest`, copying when they sit on different devices."""
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, dest)
    except FileExistsError:
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        tmp = dest.with_name(f".copy-{os.getpid()}-{dest.name}")
        try:
            shutil.copyfile(source, tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)


def propose(
    workdir: Path,
    tier: Path,
    control: Path,
    *,
    run_id: str,
    project_id: str,
    exclude: Sequence[str] = (),
) -> Path:
    """Write the proposal for the workdir's tree and put its new blobs into the tier."""
    base = _base(workdir)
    walked = walk(workdir, tier, exclude=exclude)
    known = {f.hash for f in base.files} if base else set()
    for w in (w for w in walked if w.hash not in known):
        _into_tier(w.source, tier_object(tier, w.hash))

    digest = gitbundle.refs_digest(workdir)
    header = base.header if base else None
    bundle_hash = None
    new_bundle: tuple[str, int] | None = None
    if header is not None and header.refs_digest == digest:
        bundle_hash = header.bundle_hash
    elif digest:
        control.mkdir(parents=True, exist_ok=True)
        scratch = control / "bundle.git"
        gitbundle.create_bundle(workdir, scratch)
        bundle_hash = hash_file(scratch)
        new_bundle = (bundle_hash, scratch.stat().st_size)
        _into_tier(scratch, tier_object(tier, bundle_hash))
        scratch.unlink()

    blobs = {w.hash: w.size for w in walked if w.hash not in known}
    if new_bundle and new_bundle[0] != (header.bundle_hash if header else None):
        blobs[new_bundle[0]] = new_bundle[1]

    document = {
        "project_id": project_id,
        "run_id": run_id,
        "base_version": header.version or 0 if header else 0,
        "bundle_hash": bundle_hash,
        "refs_digest": digest,
        "origin_url": gitbundle.origin_url(workdir)
        or (header.origin_url if header else None),
        "pinned_ref": header.pinned_ref if header else None,
        "files": [
            {
                "path": w.path,
                "hash": w.hash,
                "size": w.size,
                "mtime_ns": w.mtime_ns,
                "mode": w.mode,
            }
            for w in walked
        ],
        "blobs": [{"hash": h, "size": blobs[h]} for h in sorted(blobs)],
    }
    path = control / PROPOSAL
    _write_json(path, document)
    return path


def deliver(control: Path, tier: Path, store: SnapshotStore) -> dict[str, Any]:
    """Upload the proposal's blobs and post it, then mark it delivered. Returns `{}`
    when no proposal is pending, and any failure leaves it pending."""
    path = control / PROPOSAL
    document: dict[str, Any] | None = _read_json(path)
    if document is None:
        return {}
    for blob in document["blobs"]:
        upload_blob(store, blob["hash"], blob["size"], tier_object(tier, blob["hash"]))
    header = Header(
        version=None,
        base_version=document["base_version"],
        bundle_hash=document["bundle_hash"],
        refs_digest=document["refs_digest"],
        origin_url=document["origin_url"],
        pinned_ref=document["pinned_ref"],
        run_id=document["run_id"],
        cause="run",
    )
    files = [FileRow(**f) for f in document["files"]]
    version, written, merged = store.publish(header, files)
    document |= {"version": version, "written": written, "merged": merged}
    _write_json(control / DELIVERED, document)
    path.unlink()
    print(f"deliver: version {version}", file=sys.stdout, flush=True)  # noqa: T201
    return document
