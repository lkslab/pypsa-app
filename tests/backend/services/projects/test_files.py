"""The door: listing and materializing files that may live only on a backend."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.workdir.manifest import (
    read_manifest,
    store_links,
)
from pypsa_app.backend.workdir.paths import content_store, project_dir
from runner.contentstore import Fill
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.settings import settings_override
from tests.support.study import add_backend
from tests.support.waiting import async_wait_for
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

NOW = datetime(2026, 1, 1, tzinfo=UTC)
MIB = 1024 * 1024


def busy_claim_logged(caplog: pytest.LogCaptureFixture) -> bool | None:
    """True once a request is polling a busy fetch claim."""
    return any("busy fetch claim" in r.getMessage() for r in caplog.records) or None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def door(store_env) -> tuple[Session, Project, FakeComputeBackend]:
    """A project on a hub with a store, and a cluster backend named `slurm`."""
    db, _user, project = store_env
    add_backend(db, "slurm", local=False)
    fake = install_fake_backend(
        FakeComputeBackend(shares_storage=False, remote_files={})
    )
    return db, project, fake


async def index_remote(
    db: Session, project: Project, fake: FakeComputeBackend, files_: dict[str, bytes]
) -> None:
    fake.remote_files.update(files_)
    await files.refresh(db, project, "slurm")


def names(listing: files.DoorListing) -> list[tuple[str, str, str, int | None]]:
    return [(e.name, e.kind, e.state, e.size) for e in listing.entries]


async def test_index_merges_remote_files_with_the_hub_tree(door) -> None:
    db, project, fake = door
    put_file(project, "results/local.csv", b"abc")
    await index_remote(
        db, project, fake, {"results/big.nc": b"x" * 10, ".hidden/h.nc": b"h"}
    )

    listing = files.index(db, project, "results")

    assert names(listing) == [
        ("big.nc", "file", "remote", 10),
        ("local.csv", "file", "present", 3),
    ]
    assert listing.entries[0].source == "slurm"
    assert listing.entries[1].source is None
    assert (listing.path, listing.stale, listing.run_id) == (
        "results",
        False,
        None,
    )


async def test_index_lists_a_dir_that_exists_only_in_the_manifest(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"cutouts/eu/a.nc": b"aa"})

    root = files.index(db, project, "")
    inner = files.index(db, project, "cutouts")

    assert names(root) == [("cutouts", "dir", "remote", None)]
    assert names(inner) == [("eu", "dir", "remote", None)]
    assert names(files.index(db, project, "cutouts/eu")) == [
        ("a.nc", "file", "remote", 2)
    ]


async def test_index_of_an_unknown_dir_is_not_found(door) -> None:
    from pypsa_app.backend.errors import NotFoundError

    db, project, _fake = door
    with pytest.raises(NotFoundError):
        files.index(db, project, "nowhere")


async def test_index_during_a_live_run_is_stale(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"a"})
    run = add_live_run(db, project)

    listing = files.index(db, project, "")

    assert listing.stale is True
    assert listing.run_id == str(run.id)
    assert names(listing) == [("a.nc", "file", "remote", 1)]


def add_live_run(db: Session, project: Project) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run


def states(result: list[files.FileState]) -> dict[str, str]:
    return {s.path: s.state for s in result}


async def test_a_remote_file_is_fetched_into_the_store_and_linked(door) -> None:
    db, project, fake = door
    data = b"cutout bytes"
    await index_remote(db, project, fake, {"cutouts/a.nc": data})

    [state] = await files.materialize(db, project, ["cutouts/a.nc"])

    link = project_dir(project) / "cutouts/a.nc"
    assert state == files.FileState(
        "cutouts/a.nc", "fetched", size=len(data), source="slurm", run_id=None
    )
    assert link.is_symlink()
    assert link.resolve() == content_store().local_path(sha(data)).resolve()
    assert link.read_bytes() == data
    assert store_links(project_dir(project)) == ["cutouts/a.nc"]
    assert files.index(db, project, "cutouts").entries[0].state == "present"


async def test_each_remaining_state(door) -> None:
    db, project, fake = door
    put_file(project, "here.csv", b"hub")
    await index_remote(db, project, fake, {"far.nc": b"far"})
    fake.remote_files.clear()  # cluster lost it after the index

    result = await files.materialize(
        db, project, ["here.csv", "far.nc", "nothing.nc", ".git/config"]
    )

    assert states(result) == {
        "here.csv": "present",
        "far.nc": "missing",
        "nothing.nc": "missing",
        ".git/config": "missing",
    }


async def test_a_live_run_blocks_every_path(door) -> None:
    db, project, fake = door
    put_file(project, "here.csv")
    await index_remote(db, project, fake, {"far.nc": b"far"})
    run = add_live_run(db, project)

    result = await files.materialize(db, project, ["here.csv", "far.nc"])

    assert result == [
        files.FileState("here.csv", "live", run_id=str(run.id)),
        files.FileState("far.nc", "live", run_id=str(run.id)),
    ]
    assert fake.fetched == []


async def test_present_beats_a_store_link_which_beats_a_fetch(door) -> None:
    db, project, fake = door
    content = b"same"
    await index_remote(
        db, project, fake, {"a.nc": content, "b.nc": content, "c.nc": b"c"}
    )
    put_file(project, "a.nc", b"hub version")
    stored = content_store()
    src = project_dir(project) / "seed"
    src.write_bytes(content)
    stored.put(src, move=True)

    result = await files.materialize(db, project, ["a.nc", "b.nc", "c.nc"])

    assert states(result) == {"a.nc": "present", "b.nc": "fetched", "c.nc": "fetched"}
    assert (project_dir(project) / "a.nc").read_bytes() == b"hub version"
    assert fake.fetched == [["c.nc"]]


async def test_content_dedup_across_projects_makes_no_second_fetch(
    door, engine_db: Session
) -> None:
    from tests.support.workdir import materialize as provision

    db, first, fake = door
    second = Project(name="p2", workflow_sha="a" * 40)
    db.add(second)
    db.commit()
    provision(second)
    await index_remote(db, first, fake, {"x.nc": b"shared"})
    await files.refresh(db, second, "slurm")

    await files.materialize(db, first, ["x.nc"])
    [state] = await files.materialize(db, second, ["x.nc"])

    assert state.state == "fetched"
    assert fake.fetched == [["x.nc"]]
    assert (project_dir(second) / "x.nc").read_bytes() == b"shared"


async def test_a_hash_mismatch_lands_under_the_real_hash(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"m.nc": b"old"})
    fake.remote_files["m.nc"] = b"new content"

    [state] = await files.materialize(db, project, ["m.nc"])

    assert state.state == "fetched"
    assert state.mismatch is True
    assert content_store().has(sha(b"new content"))
    assert (project_dir(project) / "m.nc").read_bytes() == b"new content"
    [entry] = read_manifest(project_dir(project)).entries
    assert entry.hash == sha(b"new content")


async def test_a_hashless_file_is_fetched_and_its_hash_recorded(door) -> None:
    db, project, fake = door
    fake.hashless.add("h.nc")
    await index_remote(db, project, fake, {"h.nc": b"hh"})

    [state] = await files.materialize(db, project, ["h.nc"])

    assert (state.state, state.mismatch) == ("fetched", False)
    [entry] = read_manifest(project_dir(project)).entries
    assert entry.hash == sha(b"hh")


async def test_a_path_gone_from_the_cluster_is_missing_and_dropped(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"gone.nc": b"g"})
    del fake.remote_files["gone.nc"]

    [state] = await files.materialize(db, project, ["gone.nc"])

    assert state.state == "missing"
    assert read_manifest(project_dir(project)).entries == []


async def test_an_unknown_or_inactive_source_is_missing(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"a"})
    from pypsa_app.backend.models import ComputeBackendRow

    db.query(ComputeBackendRow).update({"is_active": False})
    db.commit()

    [state] = await files.materialize(db, project, ["a.nc"])

    assert state.state == "missing"
    assert fake.fetched == []


async def test_refresh_makes_a_new_remote_file_visible(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"a"})
    fake.remote_files["b.nc"] = b"bb"

    assert [e.name for e in files.index(db, project, "").entries] == ["a.nc"]
    await files.refresh(db, project, "slurm")

    assert [e.name for e in files.index(db, project, "").entries] == ["a.nc", "b.nc"]


async def test_refresh_of_an_unknown_source_is_not_found(door) -> None:
    from pypsa_app.backend.errors import NotFoundError

    db, project, _fake = door
    with pytest.raises(NotFoundError):
        await files.refresh(db, project, "nope")


async def test_threshold_and_cap_apply_to_the_summed_directory(door) -> None:
    db, project, fake = door
    settings_override(files_inline_fetch_mib=1, files_fetch_cap_mib=3)
    half = b"x" * (MIB // 2 + 1)
    await index_remote(
        db, project, fake, {"d/a.nc": half + b"1", "d/b.nc": half + b"2", "e.nc": b"e"}
    )

    over_inline = await files.materialize(db, project, ["d"])
    assert [(s.path, s.state, s.source) for s in over_inline] == [
        ("d/a.nc", "remote", "slurm"),
        ("d/b.nc", "remote", "slurm"),
    ]
    assert over_inline[0].size == len(half) + 1

    settings_override(files_inline_fetch_mib=1, files_fetch_cap_mib=1)
    over_cap = await files.materialize(db, project, ["d", "e.nc"])
    assert states(over_cap) == {
        "d/a.nc": "too_large",
        "d/b.nc": "too_large",
        "e.nc": "too_large",
    }

    settings_override(files_inline_fetch_mib=1, files_fetch_cap_mib=3)
    assert states(await files.materialize(db, project, ["e.nc"])) == {"e.nc": "fetched"}
    assert fake.fetched == [["e.nc"]]


async def test_a_directory_path_fetches_every_file_beneath_it(door) -> None:
    db, project, fake = door
    await index_remote(
        db, project, fake, {"d/a.nc": b"a", "d/s/b.nc": b"b", "o.nc": b"o"}
    )

    result = await files.materialize(db, project, ["d"])

    assert states(result) == {"d/a.nc": "fetched", "d/s/b.nc": "fetched"}
    assert not (project_dir(project) / "o.nc").exists()
    assert len(fake.fetched) == 1
    assert sorted(fake.fetched[0]) == ["d/a.nc", "d/s/b.nc"]


async def test_concurrent_requests_for_one_hash_fetch_once(door, caplog) -> None:
    db, project, fake = door
    caplog.set_level(logging.DEBUG, logger=files.__name__)
    await index_remote(db, project, fake, {"a.nc": b"a"})
    fake.fetch_gate = asyncio.Event()

    first = asyncio.create_task(files.materialize(db, project, ["a.nc"]))
    await async_wait_for(lambda: fake.fetched or None, timeout=5)
    second = asyncio.create_task(files.materialize(db, project, ["a.nc"]))
    await async_wait_for(lambda: busy_claim_logged(caplog), timeout=5)
    fake.fetch_gate.set()
    results = await asyncio.gather(first, second)

    assert [r[0].state for r in results] == ["fetched", "fetched"]
    assert fake.fetched == [["a.nc"]]


async def test_a_file_behind_a_cluster_symlink_is_remote_and_fetchable(door) -> None:
    db, project, fake = door
    fake.linked.add("cutouts/era5.nc")
    await index_remote(db, project, fake, {"cutouts/era5.nc": b"era5"})

    listing = files.index(db, project, "cutouts")
    assert names(listing) == [("era5.nc", "file", "remote", 4)]

    [state] = await files.materialize(db, project, ["cutouts/era5.nc"])
    assert state.state == "fetched"
    assert (project_dir(project) / "cutouts/era5.nc").read_bytes() == b"era5"


async def test_a_busy_claim_answers_remote_after_the_wait(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"a"})
    settings_override(files_claim_wait=0.1)
    holder = content_store().begin(sha(b"a"))
    assert holder is not None
    try:
        [state] = await files.materialize(db, project, ["a.nc"])
    finally:
        holder.close()

    assert state.state == "remote"
    assert fake.fetched == []


async def test_a_cancelled_claim_wait_does_not_leak_the_lock(door, caplog) -> None:
    db, project, fake = door
    caplog.set_level(logging.DEBUG, logger=files.__name__)
    await index_remote(db, project, fake, {"a.nc": b"a"})
    settings_override(files_claim_wait=30)
    store = content_store()
    other = sha(b"a")
    holder = store.begin(other)
    assert holder is not None

    waiting = asyncio.create_task(files.materialize(db, project, ["a.nc"]))
    await async_wait_for(lambda: busy_claim_logged(caplog), timeout=5)
    assert not waiting.done()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    holder.close()

    again = store.begin(other, wait=False)
    assert isinstance(again, Fill)
    again.close()
