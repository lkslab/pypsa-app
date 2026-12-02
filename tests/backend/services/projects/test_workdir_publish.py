"""The workdir write entry points request a publish, and an upload lands in the tier."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import StorePublishRequest
from pypsa_app.backend.services.projects.workdir import (
    upload_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.services.runs.compute import store_link_patterns
from pypsa_app.backend.workdir.manifest import (
    apply_fetched,
    link_hash,
    replace_source,
    store_links,
)
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from runner.mirrorfiles import MirrorEntry
from tests.support.hubstore import moto_bucket
from tests.support.users import editor_access

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    db, _user, project = store_env
    for _ in moto_bucket(monkeypatch):
        yield db, project


def _causes() -> list[str]:
    with new_session() as other:
        return [r.cause for r in other.scalars(sa.select(StorePublishRequest)).all()]


def test_a_browser_upload_leaves_a_tier_link_and_a_pending_request(world) -> None:
    db, project = world

    upload_workdir_file(db, editor_access(project), "data/in.csv", [b"ab", b"cd"])

    path = project_dir(project) / "data/in.csv"
    assert path.is_symlink()
    assert path.resolve().is_relative_to(store_dir().resolve())
    assert path.read_bytes() == b"abcd"
    assert store_links(project_dir(project)) == ["data/in.csv"]
    assert _causes() == ["upload"]


def test_an_agent_write_stays_a_regular_file_and_requests_a_publish(world) -> None:
    db, project = world

    write_workdir_file(db, editor_access(project), "notes.txt", "hello")

    path = project_dir(project) / "notes.txt"
    assert not path.is_symlink()
    assert path.read_text() == "hello"
    assert _causes() == ["write"]


def test_a_write_over_a_tier_link_replaces_the_link(world) -> None:
    db, project = world
    upload_workdir_file(db, editor_access(project), "in.csv", [b"old"])

    write_workdir_file(db, editor_access(project), "in.csv", "new")

    path = project_dir(project) / "in.csv"
    assert not path.is_symlink()
    assert path.read_text() == "new"
    assert store_links(project_dir(project)) == []


def test_a_failed_upload_requests_nothing(world) -> None:
    db, project = world

    def chunks():
        yield b"x"
        raise OSError("disk gone")

    with pytest.raises(OSError, match="disk gone"):
        upload_workdir_file(db, editor_access(project), "in.csv", chunks())

    assert _causes() == []
    assert not (project_dir(project) / "in.csv").exists()


def _tier_object(content: bytes) -> tuple[Path, str]:
    digest = hashlib.sha256(content).hexdigest()
    obj = store_dir().resolve() / "objects" / digest[:2] / digest
    obj.parent.mkdir(parents=True, exist_ok=True)
    obj.write_bytes(content)
    return obj, digest


def _name(workdir: Path, named: dict[str, str]) -> None:

    entries = [
        MirrorEntry(
            path=path, kind="file", size=1, mtime=0.0, hash=digest, link_target=None
        )
        for path, digest in named.items()
    ]
    replace_source(workdir, "cluster", "r", entries, datetime.now(UTC))


def test_a_filled_link_is_skipped_and_a_differing_or_unnamed_one_is_pushed(
    world,
) -> None:

    db, project = world
    workdir = project_dir(project)
    upload_workdir_file(db, editor_access(project), "unnamed.csv", [b"mine"])
    obj, digest = _tier_object(b"fill")
    (workdir / "fill.nc").symlink_to(obj)
    (workdir / "moved.nc").symlink_to(obj)
    _name(workdir, {"fill.nc": digest, "moved.nc": "cd" * 32})

    assert store_link_patterns(str(workdir), filled_only=True) == ["/fill.nc"]
    assert len(store_link_patterns(str(workdir))) == 3


def test_a_link_through_a_symlinked_store_path_is_hashed_by_its_name(
    world, tmp_path: Path
) -> None:
    _, project = world
    workdir = project_dir(project)
    obj, digest = _tier_object(b"fill")
    alias = tmp_path / "alias"
    alias.symlink_to(store_dir())
    (workdir / "fill.nc").symlink_to(alias / obj.relative_to(store_dir()))
    (workdir / "up.csv").symlink_to(alias / obj.relative_to(store_dir()))
    _name(workdir, {"fill.nc": digest})

    assert link_hash(workdir / "fill.nc") == digest
    assert store_link_patterns(str(workdir), filled_only=True) == ["/fill.nc"]


def test_an_unnamed_link_with_an_unreadable_hash_is_not_a_fill_link(
    world, tmp_path: Path
) -> None:
    _, project = world
    workdir = project_dir(project)
    obj, _ = _tier_object(b"fill")
    alias = tmp_path / "alias"
    alias.symlink_to(store_dir())
    (workdir / "up.csv").symlink_to(alias / obj.relative_to(store_dir()))

    assert store_link_patterns(str(workdir), filled_only=True) == []


def test_a_stale_fill_link_is_evicted_at_index_and_a_changed_hash_is_kept(
    world,
) -> None:

    _, project = world
    workdir = project_dir(project)
    obj, digest = _tier_object(b"fill")
    (workdir / "stale.nc").symlink_to(obj)
    (workdir / "gone.nc").symlink_to(obj)
    (workdir / "hub.nc").symlink_to(obj)

    entries = [
        MirrorEntry(
            path=p, kind="file", size=1, mtime=0.0, hash=digest, link_target=None
        )
        for p in ("stale.nc", "gone.nc", "hub.nc")
    ]
    replace_source(workdir, "cluster", "r", entries, datetime.now(UTC))
    other, _ = _tier_object(b"authored")
    (workdir / "hub.nc").unlink()
    (workdir / "hub.nc").symlink_to(other)

    fresh = [e.model_copy(update={"hash": "ef" * 32}) for e in entries[:1]]
    fresh.append(entries[2].model_copy(update={"hash": "ef" * 32}))
    replace_source(workdir, "cluster", "r2", fresh, datetime.now(UTC))

    assert not (workdir / "stale.nc").is_symlink()
    assert not (workdir / "gone.nc").is_symlink()
    assert (workdir / "hub.nc").is_symlink()
    apply_fetched(workdir, {}, ["hub.nc"])
    assert (workdir / "hub.nc").is_symlink()


def test_regenerated_cluster_output_survives_the_next_stage_after_eviction(
    world,
) -> None:

    _, project = world
    workdir = project_dir(project)
    obj, digest = _tier_object(b"fill")
    (workdir / "out.nc").symlink_to(obj)
    entry = MirrorEntry(
        path="out.nc", kind="file", size=1, mtime=0.0, hash=digest, link_target=None
    )
    replace_source(workdir, "cluster", "r", [entry], datetime.now(UTC))
    new = entry.model_copy(update={"hash": "ef" * 32})
    replace_source(workdir, "cluster", "r2", [new], datetime.now(UTC))
    (workdir / "out.nc").write_bytes(b"regenerated")  # the next collect pulls it

    assert store_link_patterns(str(workdir)) == []


def test_a_re_upload_at_a_manifest_named_path_is_not_a_fill_link(
    world,
) -> None:

    db, project = world
    workdir = project_dir(project)
    _, old_digest = _tier_object(b"old")
    _name(workdir, {"in.csv": old_digest})

    upload_workdir_file(db, editor_access(project), "in.csv", [b"new"])

    assert store_link_patterns(str(workdir), filled_only=True) == []
    assert store_link_patterns(str(workdir)) == ["/in.csv"]


def test_a_failed_re_upload_keeps_the_existing_tier_link(world) -> None:

    db, project = world
    upload_workdir_file(db, editor_access(project), "in.csv", [b"first"])
    path = project_dir(project) / "in.csv"

    def broken():
        yield b"par"
        msg = "connection dropped"
        raise OSError(msg)

    with pytest.raises(OSError, match="dropped"):
        upload_workdir_file(db, editor_access(project), "in.csv", broken())

    assert path.is_symlink()
    assert path.read_bytes() == b"first"
