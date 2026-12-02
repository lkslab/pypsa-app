"""The per-project manifest and the store-link list under the app dir."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pypsa_app.backend.workdir import manifest
from runner.control import APP_DIR
from runner.mirrorfiles import MirrorEntry
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _entry(path: str, size: int = 1, hash_: str | None = None) -> MirrorEntry:
    return MirrorEntry(
        path=path, kind="file", size=size, mtime=1.0, hash=hash_, link_target=None
    )


def test_absent_or_unreadable_manifest_reads_empty(tmp_path: Path) -> None:
    assert manifest.read_manifest(tmp_path).entries == []
    (tmp_path / APP_DIR).mkdir()
    (tmp_path / APP_DIR / "files.json").write_text("{not json")
    assert manifest.read_manifest(tmp_path) == manifest.Manifest()


def test_replace_source_round_trips_with_header(tmp_path: Path) -> None:
    manifest.replace_source(tmp_path, "slurm", "run-1", [_entry("a.nc", 5)], NOW)

    got = manifest.read_manifest(tmp_path)

    assert got.sources["slurm"].run_id == "run-1"
    assert got.sources["slurm"].indexed_at == NOW
    assert [(e.path, e.size, e.source) for e in got.entries] == [("a.nc", 5, "slurm")]


def test_refresh_keeps_the_collect_header_and_a_collect_clears_refreshed_at(
    tmp_path: Path,
) -> None:
    later = datetime(2026, 2, 1, tzinfo=UTC)
    manifest.replace_source(tmp_path, "a", "r1", [_entry("x")], NOW)

    manifest.replace_source(tmp_path, "a", None, [_entry("y")], later, refresh=True)

    header = manifest.read_manifest(tmp_path).sources["a"]
    assert (header.run_id, header.indexed_at, header.refreshed_at) == ("r1", NOW, later)
    assert [e.path for e in manifest.read_manifest(tmp_path).entries] == ["y"]

    manifest.replace_source(tmp_path, "a", "r2", [_entry("z")], later)
    assert manifest.read_manifest(tmp_path).sources["a"].refreshed_at is None


def test_reindexing_one_source_keeps_the_other(tmp_path: Path) -> None:
    manifest.replace_source(tmp_path, "a", "r1", [_entry("x"), _entry("y")], NOW)
    manifest.replace_source(tmp_path, "b", "r2", [_entry("z")], NOW)

    manifest.replace_source(tmp_path, "a", "r3", [_entry("x2")], NOW)

    got = manifest.read_manifest(tmp_path)
    assert sorted((e.path, e.source) for e in got.entries) == [
        ("x2", "a"),
        ("z", "b"),
    ]
    assert got.sources["a"].run_id == "r3"


def test_new_entries_win_a_path_clash(tmp_path: Path) -> None:
    manifest.replace_source(tmp_path, "a", None, [_entry("x", 1)], NOW)

    manifest.replace_source(tmp_path, "b", None, [_entry("x", 2)], NOW)

    got = manifest.read_manifest(tmp_path)
    assert [(e.path, e.size, e.source) for e in got.entries] == [("x", 2, "b")]


def test_apply_fetched_updates_hashes_and_drops_paths(tmp_path: Path) -> None:
    manifest.replace_source(tmp_path, "a", None, [_entry("x"), _entry("y")], NOW)

    manifest.apply_fetched(tmp_path, {"x": "abc"}, ["y"])

    got = manifest.read_manifest(tmp_path)
    assert [(e.path, e.hash) for e in got.entries] == [("x", "abc")]


def test_store_links_finds_links_without_a_file_and_skips_plain_files(
    engine_db, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    settings_override(store_dir=str(store), mode="server")
    obj = store / "obj"
    obj.write_bytes(b"x")
    work = tmp_path / "work"
    work.mkdir()
    (work / "sub").mkdir()
    (work / "kept").symlink_to(obj)
    (work / "sub" / "deep").symlink_to(obj)
    (work / "plain").write_text("now a file")
    (work / "elsewhere").symlink_to(tmp_path / "other")
    (work / "dangling").symlink_to(store / "missing")

    assert manifest.store_links(work) == ["kept", "sub/deep"]


def test_store_links_does_not_enter_the_snapshot_excluded_dirs(
    engine_db, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    settings_override(store_dir=str(store), mode="server")
    obj = store / "obj"
    obj.write_bytes(b"x")
    work = tmp_path / "work"
    for skipped in (".snakemake/conda", ".pypsa-app/state", "sub/.git"):
        (work / skipped).mkdir(parents=True)
        (work / skipped / "link").symlink_to(obj)
    (work / ".snakemake" / "log").mkdir()
    (work / ".snakemake" / "log" / "link").symlink_to(obj)

    assert manifest.store_links(work) == [".snakemake/log/link"]
