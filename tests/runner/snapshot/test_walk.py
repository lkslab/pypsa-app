"""The workdir walk: what it lists, and when it rehashes."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from typing import TYPE_CHECKING

from runner.plugin.pypsa_app_snapshot.walk import hash_file, walk
from tests.support.xattr import plant_guest_stat

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes, mtime_s: int = 1_600_000_000) -> Path:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(mtime_s * 10**9, mtime_s * 10**9))
    return path


def by_path(rows: list) -> dict[str, str]:
    return {r.path: r.hash for r in rows}


def test_walk_sees_a_changed_an_added_and_a_deleted_file(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "keep.txt", b"keep")
    put(work, "edit.txt", b"one")
    put(work, "gone.txt", b"bye")
    assert by_path(walk(work, tier)) == {
        "keep.txt": sha(b"keep"),
        "edit.txt": sha(b"one"),
        "gone.txt": sha(b"bye"),
    }

    put(work, "edit.txt", b"two!", mtime_s=1_600_000_100)
    put(work, "sub/new.txt", b"new")
    (work / "gone.txt").unlink()
    rows = walk(work, tier)
    assert by_path(rows) == {
        "keep.txt": sha(b"keep"),
        "edit.txt": sha(b"two!"),
        "sub/new.txt": sha(b"new"),
    }
    edit = next(r for r in rows if r.path == "edit.txt")
    assert (edit.size, edit.mtime_ns) == (4, 1_600_000_100 * 10**9)


def test_unchanged_entries_are_not_rehashed(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    path = put(work, "a.txt", b"aaaa")
    walk(work, tier)

    hashed: list[Path] = []
    real = hash_file

    def counting(p: Path) -> str:
        hashed.append(p)
        return real(p)

    walk(work, tier, hasher=counting)
    assert hashed == []

    # Same size and mtime, different bytes: the cache is trusted, not the content.
    ino = path.stat().st_ino
    path.write_bytes(b"bbbb")
    os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)
    assert path.stat().st_ino == ino
    assert by_path(walk(work, tier, hasher=counting)) == {"a.txt": sha(b"aaaa")}
    assert hashed == []


def test_walk_rehashes_a_file_touched_within_the_racy_window(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    path = put(work, "fresh.txt", b"aaaa")
    walk(work, tier)
    st = path.stat()
    # The previous walk ran in the same tick the file was last written.
    state_file = work / ".pypsa-app/state/walk.json"
    state = json.loads(state_file.read_text())
    state["written_ns"] = st.st_mtime_ns
    state_file.write_text(json.dumps(state))

    path.write_bytes(b"bbbb")
    os.utime(path, ns=(st.st_mtime_ns, st.st_mtime_ns))
    assert by_path(walk(work, tier)) == {"fresh.txt": sha(b"bbbb")}


def test_walk_never_lists_excludes(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    for rel in (
        ".git/HEAD",
        ".pixi/envs/x",
        ".pypsa-app/state/walk.json",
        ".snakemake/conda/x",
        ".snakemake/storage/y/z",
        ".snakemake/singularity/s",
    ):
        put(work, rel, b"x")
    put(work, ".snakemake/metadata/m", b"m")
    put(work, ".pypsa-app/notes.md", b"n")
    put(work, "results/a.csv", b"a")
    assert sorted(by_path(walk(work, tier))) == [
        ".pypsa-app/notes.md",
        ".snakemake/metadata/m",
        "results/a.csv",
    ]


def test_walk_takes_tier_links_from_the_target_and_skips_other_links(
    tmp_path: Path,
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    digest = sha(b"payload")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"payload")
    link = work / "results" / "out.nc"
    link.parent.mkdir()
    link.symlink_to(blob)
    os.utime(link, ns=(1_500_000_000 * 10**9,) * 2, follow_symlinks=False)
    put(work, "real.txt", b"r")
    (work / "other").symlink_to(work / "real.txt")

    rows = {r.path: r for r in walk(work, tier)}
    assert sorted(rows) == ["real.txt", "results/out.nc"]
    out = rows["results/out.nc"]
    assert (out.hash, out.size, out.mtime_ns) == (
        digest,
        7,
        1_500_000_000 * 10**9,
    )
    assert out.source == blob


def test_a_link_whose_blob_was_evicted_keeps_its_row(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    digest = sha(b"payload")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"payload")
    link = work / "out.nc"
    link.symlink_to(blob)
    os.utime(link, ns=(1_500_000_000 * 10**9,) * 2, follow_symlinks=False)
    state = work / ".pypsa-app/state/walk.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        json.dumps(
            {
                "written_ns": 1,
                "entries": {"out.nc": [0, 7, 1_500_000_000 * 10**9, digest, 0o664]},
            }
        )
    )

    blob.unlink()
    rows = walk(work, tier)
    assert [(r.path, r.hash, r.size, r.mode) for r in rows] == [
        ("out.nc", digest, 7, 0o664)
    ]


def test_walk_takes_a_guest_pseudo_symlink_like_a_real_link(tmp_path: Path) -> None:
    # A microvm guest's symlink lands on the host as a file holding its target.
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    digest = sha(b"payload")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"payload")
    for rel, target in (("results/out.nc", blob), ("escape", work / "real.txt")):
        pseudo = put(work, rel, str(target).encode(), mtime_s=1_500_000_000)
        plant_guest_stat(
            pseudo, uid=os.getuid(), gid=os.getgid(), mode=stat.S_IFLNK | 0o777
        )
    put(work, "real.txt", b"r")

    rows = {r.path: r for r in walk(work, tier)}
    assert sorted(rows) == ["real.txt", "results/out.nc"]
    out = rows["results/out.nc"]
    assert (out.hash, out.size, out.mtime_ns, out.source) == (
        digest,
        7,
        1_500_000_000 * 10**9,
        blob,
    )


def test_the_racy_cutoff_comes_from_the_filesystem_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    put(work, "a.txt", b"a")
    monkeypatch.setattr(time, "time_ns", lambda: 4 * 10**18)
    walk(work, tier)
    saved = json.loads((work / ".pypsa-app/state/walk.json").read_text())
    assert saved["written_ns"] < 3 * 10**18


def test_walk_skips_the_run_control_directories(tmp_path: Path) -> None:
    put(tmp_path, "a.txt", b"a")
    put(tmp_path, ".pypsa-app/runs/x/store-token", b"secret")

    rows = walk(tmp_path, tmp_path / "tier")

    assert [r.path for r in rows] == ["a.txt"]


def test_walk_exclude_patterns_drop_the_paths_under_them(tmp_path: Path) -> None:
    put(tmp_path, "a.txt", b"a")
    put(tmp_path, "r/one.record/data.bin", b"1")
    put(tmp_path, "r/two.txt", b"2")

    rows = walk(tmp_path, tmp_path / "tier", exclude=("*.record",))

    assert [r.path for r in rows] == ["a.txt", "r/two.txt"]
