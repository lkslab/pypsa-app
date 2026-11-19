"""The door: listing and materializing files that may live only on a backend."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import boto3
import pytest
import sqlalchemy as sa
from moto import mock_aws

from pypsa_app.backend.bucket import bucket as shared_bucket
from pypsa_app.backend.models import (
    ComputeBackendRow,
    FileFill,
    Job,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.projects import files, fill
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.workdir.manifest import (
    ManifestEntry,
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


async def test_a_live_run_blocks_every_path_not_on_the_hub(door) -> None:
    db, project, fake = door
    put_file(project, "here.csv")
    await index_remote(db, project, fake, {"far.nc": b"far"})
    run = add_live_run(db, project)

    result = await files.materialize(db, project, ["here.csv", "far.nc"])

    assert result == [
        files.FileState("here.csv", "present", size=1),
        files.FileState("far.nc", "live", run_id=str(run.id)),
    ]
    assert fake.fetched == []


async def test_a_store_hit_during_a_live_run_is_live(door) -> None:
    db, project, fake = door
    content = b"same"
    await index_remote(db, project, fake, {"b.nc": content})
    src = project_dir(project) / "seed"
    src.write_bytes(content)
    content_store().put(src, move=True)
    run = add_live_run(db, project)

    result = await files.materialize(db, project, ["b.nc"])

    assert result == [files.FileState("b.nc", "live", run_id=str(run.id))]
    assert not (project_dir(project) / "b.nc").exists()


async def test_a_per_call_cap_below_the_inline_threshold_is_remote(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"x" * 100})

    [small] = await files.materialize(db, project, ["a.nc"], cap_bytes=99)
    assert (small.state, small.size) == ("remote", 100)
    assert fake.fetched == []

    [ok] = await files.materialize(db, project, ["a.nc"], cap_bytes=100)
    assert ok.state == "fetched"

    settings_override(files_fetch_cap_mib=0)
    await index_remote(db, project, fake, {"b.nc": b"y" * 100})
    [big] = await files.materialize(db, project, ["b.nc"], cap_bytes=1)
    assert big.state == "too_large"


async def test_the_per_call_cap_applies_to_a_directory_sum(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"d/a.nc": b"a" * 60, "d/b.nc": b"b" * 60})

    result = await files.materialize(db, project, ["d"], cap_bytes=100)

    assert states(result) == {"d/a.nc": "remote", "d/b.nc": "remote"}
    assert fake.fetched == []


async def test_refresh_keeps_the_run_id_and_sets_refreshed_at(door) -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.services.runs.live import RunInProgressError
    from pypsa_app.backend.workdir.manifest import read_manifest, replace_source

    db, project, fake = door
    when = datetime(2026, 1, 1, tzinfo=UTC)
    replace_source(project_dir(project), "slurm", "run-7", [], when)
    fake.remote_files["a.nc"] = b"a"

    header = await files.refresh(db, project, "slurm")

    assert (header.run_id, header.indexed_at) == ("run-7", when)
    assert header.refreshed_at is not None
    assert read_manifest(project_dir(project)).sources["slurm"] == header
    assert [e.name for e in files.index(db, project, "").entries] == ["a.nc"]
    assert list(await files.refresh_sources(db, project, None)) == ["slurm"]
    with pytest.raises(NotFoundError):
        await files.refresh_sources(db, project, ["nope"])

    add_live_run(db, project)
    with pytest.raises(RunInProgressError):
        await files.refresh(db, project, "slurm")


async def test_refresh_sources_is_all_or_nothing_and_skips_stale_on_none(door) -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.models import ComputeBackendRow
    from pypsa_app.backend.workdir.manifest import read_manifest, replace_source

    db, project, fake = door
    when = datetime(2026, 1, 1, tzinfo=UTC)
    replace_source(project_dir(project), "gone", "run-1", [], when)
    fake.remote_files["a.nc"] = b"a"

    with pytest.raises(NotFoundError):
        await files.refresh_sources(db, project, ["slurm", "nope"])
    assert "slurm" not in read_manifest(project_dir(project)).sources

    await files.refresh(db, project, "slurm")
    assert list(await files.refresh_sources(db, project, None)) == ["slurm"]

    db.query(ComputeBackendRow).update({"is_active": False})
    db.commit()
    assert await files.refresh_sources(db, project, None) == {}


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

    over_inline = await files.materialize(db, project, ["d"])
    assert [(s.path, s.state, s.source) for s in over_inline] == [
        ("d/a.nc", "filling", "slurm"),
        ("d/b.nc", "filling", "slurm"),
    ]
    assert over_inline[0].size == len(half) + 1
    assert over_inline[0].bytes_total == 2 * (len(half) + 1)
    assert count(db, FileFill) == 1


async def test_a_directory_path_fetches_every_file_beneath_it(door) -> None:
    db, project, fake = door
    await index_remote(
        db, project, fake, {"d/a.nc": b"a", "d/s/b.nc": b"b", "o.nc": b"o"}
    )

    result = await files.materialize(db, project, ["d"])

    assert states(result) == {"d/a.nc": "fetched", "d/s/b.nc": "fetched"}
    assert not (project_dir(project) / "o.nc").exists()
    assert fake.fetched == [["d/a.nc"], ["d/s/b.nc"]]


async def test_concurrent_requests_for_one_hash_fetch_once(door, caplog) -> None:
    db, project, fake = door
    caplog.set_level(logging.DEBUG, logger=fill.__name__)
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
    caplog.set_level(logging.DEBUG, logger=fill.__name__)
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


def open_fill_row(db: Session, project: Project, paths: list[str]) -> FileFill:
    """An open fill over `paths` of the `slurm` source, half done."""
    entries = [
        e for e in read_manifest(project_dir(project)).entries if e.path in paths
    ]
    row = fill.start_fill(db, project, "slurm", entries)
    row.status = "running"
    row.bytes_done = 1
    db.commit()
    return row


def count(db: Session, model: type) -> int:
    return db.scalar(sa.select(sa.func.count()).select_from(model)) or 0


async def test_a_path_in_an_open_fill_is_filling_with_its_progress(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})
    row = open_fill_row(db, project, ["a.nc", "b.nc"])

    [state] = await files.materialize(db, project, ["a.nc"])

    assert state == files.FileState(
        "a.nc",
        "filling",
        size=4,
        source="slurm",
        bytes_done=1,
        bytes_total=6,
        fill_id=str(row.id),
    )
    assert fake.fetched == []
    with pytest.raises(files.FillingFileError) as exc:
        files.raise_unless_servable(state)
    assert exc.value.extras()["fill_id"] == str(row.id)
    assert exc.value.extras()["bytes_total"] == 6


async def test_index_marks_a_file_inside_an_open_fill_as_filling(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"d/a.nc": b"aaaa", "o.nc": b"o"})
    open_fill_row(db, project, ["d/a.nc"])

    listing = files.index(db, project, "d")
    [entry] = listing.entries
    assert (entry.state, entry.bytes_done, entry.bytes_total) == ("filling", 1, 4)
    top = {e.name: e.state for e in files.index(db, project, "").entries}
    assert top == {"d": "remote", "o.nc": "remote"}


async def test_a_second_request_joins_the_fill_without_a_new_row_or_job(door) -> None:
    db, project, fake = door
    settings_override(files_inline_fetch_mib=0)
    await index_remote(db, project, fake, {"a.nc": b"aaaa", "b.nc": b"bb"})

    [first] = await files.materialize(db, project, ["a.nc"])
    [second] = await files.materialize(db, project, ["a.nc"])

    assert first.state == second.state == "filling"
    assert first.fill_id == second.fill_id
    assert count(db, FileFill) == 1
    assert count(db, Job) == 1
    assert fake.fetched == []


async def test_inline_and_background_both_go_through_fetch_entries(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"d/a.nc": b"a", "d/b.nc": b"b"})

    inline = await files.materialize(db, project, ["d"])
    assert states(inline) == {"d/a.nc": "fetched", "d/b.nc": "fetched"}
    assert fake.fetched == [["d/a.nc"], ["d/b.nc"]]

    settings_override(files_inline_fetch_mib=0)
    await index_remote(db, project, fake, {"e/a.nc": b"1", "e/b.nc": b"2"})
    [row_state] = (await files.materialize(db, project, ["e/a.nc"]))[:1]
    assert row_state.state == "filling"
    assert row_state.bytes_total == 1  # only the requested path is planned
    await fill.run_fill(uuid.UUID(row_state.fill_id))
    assert fake.fetched[2:] == [["e/a.nc"]]
    assert (project_dir(project) / "e/a.nc").read_bytes() == b"1"


async def test_too_large_still_wins_over_filling_for_the_rest(door) -> None:
    db, project, fake = door
    settings_override(files_inline_fetch_mib=0, files_fetch_cap_mib=1)
    await index_remote(db, project, fake, {"a.nc": b"aaaa", "big.nc": b"x" * (MIB + 1)})
    open_fill_row(db, project, ["a.nc"])

    result = await files.materialize(db, project, ["a.nc", "big.nc"])

    assert states(result) == {"a.nc": "filling", "big.nc": "too_large"}
    assert count(db, FileFill) == 1


def _entry(path: str, size: int = 1) -> ManifestEntry:
    return ManifestEntry(
        path=path,
        kind="file",
        size=size,
        mtime=0.0,
        hash=None,
        link_target=None,
        source="slurm",
    )


def _open_fill(*paths: str) -> FileFill:
    return FileFill(id=uuid.uuid4(), paths=list(paths), bytes_done=3, bytes_total=9)


def test_triage_joins_a_path_in_a_fill_even_for_a_store_hit() -> None:
    fill_ = _open_fill("a.nc")

    t = files.triage([files.Ready(_entry("a.nc"), "d" * 64)], [fill_])

    assert t.ready == []
    assert t.pending == {}
    joined = t.joined["a.nc"]
    assert (joined.state, joined.fill_id) == ("filling", str(fill_.id))
    assert (joined.bytes_done, joined.bytes_total) == (3, 9)


def test_triage_gives_a_path_to_the_oldest_fill() -> None:
    older, newer = _open_fill("a.nc"), _open_fill("a.nc")

    t = files.triage([files.Pending(_entry("a.nc"))], [older, newer])

    assert t.joined["a.nc"].fill_id == str(older.id)


def test_triage_buckets_ready_and_pending_and_skips_planned_states() -> None:
    hit = files.Ready(_entry("hit.nc"), "d" * 64)
    planned = [
        FileState("hub.nc", "present"),
        hit,
        files.Pending(_entry("new.nc", 1)),
        files.Pending(_entry("new.nc", 2)),
    ]

    t = files.triage(planned, [])

    assert t.joined == {}
    assert t.ready == [hit]
    assert list(t.pending) == ["new.nc"]
    assert t.pending["new.nc"].size == 2


@pytest.fixture
def shared(door):
    """The door with a moto bucket configured through settings."""
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="store")
        settings_override(
            mode="server",
            database_url="postgresql://u:p@db/app",
            redis_url="redis://cache:6379/0",
            store_bucket_endpoint="https://s3.us-east-1.amazonaws.com",
            store_bucket_name="store",
            store_bucket_access_key_id="k",
            store_bucket_secret_access_key="s",
        )
        shared_bucket.cache_clear()
        client = shared_bucket()
        yield (*door, client)
        shared_bucket.cache_clear()


def publish(client, data: bytes) -> str:
    client._client.put_object(Bucket="store", Key=f"objects/{sha(data)}", Body=data)
    return sha(data)


async def test_a_bucket_hash_is_linked_with_no_fetch(shared) -> None:
    db, project, fake, client = shared
    data = b"in the bucket"
    await index_remote(db, project, fake, {"a.nc": data})
    publish(client, data)

    [state] = await files.materialize(db, project, ["a.nc"])

    assert state.state == "fetched"
    assert fake.fetched == []
    assert (project_dir(project) / "a.nc").read_bytes() == data
    assert content_store().holds(sha(data))


async def test_a_bucket_hash_is_linked_when_the_source_has_no_backend(shared) -> None:
    db, project, fake, client = shared
    data = b"in the bucket"
    await index_remote(db, project, fake, {"a.nc": data, "b.nc": b"not there"})
    publish(client, data)
    db.query(ComputeBackendRow).update({"is_active": False})
    db.commit()

    result = await files.materialize(db, project, ["a.nc", "b.nc"])

    assert states(result) == {"a.nc": "fetched", "b.nc": "missing"}
    assert fake.fetched == []
    assert (project_dir(project) / "a.nc").read_bytes() == data


async def test_a_big_bucket_pull_with_no_backend_fills_in_the_background(
    shared,
) -> None:
    db, project, fake, client = shared
    data = b"in the bucket"
    await index_remote(db, project, fake, {"a.nc": data, "b.nc": b"not there"})
    publish(client, data)
    db.query(ComputeBackendRow).update({"is_active": False})
    db.commit()
    settings_override(files_inline_fetch_mib=0)

    result = await files.materialize(db, project, ["a.nc", "b.nc"])

    assert states(result) == {"a.nc": "filling", "b.nc": "filling"}
    assert not content_store().holds(sha(data))
    await fill.run_fill(uuid.UUID(result[0].fill_id))
    assert (project_dir(project) / "a.nc").read_bytes() == data
    assert not (project_dir(project) / "b.nc").exists()
    assert fake.fetched == []
    row = db.query(FileFill).one()
    db.refresh(row)
    assert row.status == "failed"
    assert "b.nc" in (row.error or "")


async def test_no_bucket_and_no_backend_answers_missing_at_any_size(door) -> None:
    db, project, fake = door
    await index_remote(db, project, fake, {"a.nc": b"only on the cluster"})
    db.query(ComputeBackendRow).update({"is_active": False})
    db.commit()
    settings_override(files_inline_fetch_mib=0)

    result = await files.materialize(db, project, ["a.nc"])

    assert states(result) == {"a.nc": "missing"}
    assert db.query(FileFill).count() == 0
    assert fake.fetched == []


async def test_order_is_present_then_local_then_bucket_then_mirror(shared) -> None:
    db, project, fake, client = shared
    await index_remote(
        db,
        project,
        fake,
        {"p.nc": b"p", "l.nc": b"l", "b.nc": b"b", "m.nc": b"m"},
    )
    put_file(project, "p.nc", b"hub version")
    src = project_dir(project) / "seed"
    src.write_bytes(b"l")
    content_store().put(src, move=True)
    publish(client, b"b")
    assert client.head(sha(b"l")) is None

    result = await files.materialize(db, project, ["p.nc", "l.nc", "b.nc", "m.nc"])

    assert states(result) == {
        "p.nc": "present",
        "l.nc": "fetched",
        "b.nc": "fetched",
        "m.nc": "fetched",
    }
    assert fake.fetched == [["m.nc"]]


async def test_a_bucket_miss_still_fetches_from_the_mirror_and_uploads_nothing(
    shared,
) -> None:
    db, project, fake, client = shared
    data = b"only on the mirror"
    await index_remote(db, project, fake, {"a.nc": data})

    [state] = await files.materialize(db, project, ["a.nc"])

    assert state.state == "fetched"
    assert fake.fetched == [["a.nc"]]
    assert client.head(sha(data)) is None


async def test_a_bucket_hash_obeys_the_size_caps(shared) -> None:
    db, project, fake, client = shared
    data = b"x" * (2 * MIB)
    await index_remote(db, project, fake, {"a.nc": data})
    publish(client, data)

    [state] = await files.materialize(db, project, ["a.nc"], cap_bytes=MIB)

    assert state.state == "remote"
    assert not content_store().holds(sha(data))
