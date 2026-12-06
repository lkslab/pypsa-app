"""A project's networks are the datarecord directories its workdir holds.

Drives the listing route: files dropped into a workdir convert into records
next to them, and the listing is the only view of that.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from pypsa_app.backend.api.routes.project_networks import router
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    NetworkSourceVerdict,
    ProjectRole,
    Run,
    RunStatus,
    SourceOrigin,
    User,
    VerdictKind,
)
from pypsa_app.backend.services.networks import export, reconcile, scan
from pypsa_app.backend.services.networks.records import require_network
from pypsa_app.backend.services.networks.verdicts import (
    db_clock,
    prune_verdicts,
    read_verdicts,
    set_verdict,
)
from pypsa_app.backend.services.projects.workdir import workdir_listing
from pypsa_app.backend.workdir.networks import discard_orphan_record, scan_networks
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    convert_to_record,
    read_stamp,
)
from pypsa_app.backend.workdir.uploads import place_upload_source, publish_upload_source
from tests.support.git import mark_checkout
from tests.support.jobs import drain_jobs
from tests.support.networks import (
    add_record_network,
    age_verdict,
    clashing_network_file,
    corrupt_stamp,
    cutout_stub_nc,
    listing,
    settled,
    sited_network,
    unconvertible_network,
)
from tests.support.users import add_member, add_project, add_user, authenticate_as
from tests.support.waiting import wait_for
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def drained_until(check, **kwargs):
    """``wait_for`` that runs the queued conversions before each check."""

    def drained():
        drain_jobs(kinds=("reconcile", "task"))
        return check()

    return wait_for(drained, **kwargs)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((router, "/projects"),)


@pytest.fixture
def env(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> tuple[FastAPI, Project, Path]:
    # Records here are written a moment before the sweep looks at them.
    monkeypatch.setattr(scan, "ORPHAN_GRACE_SECONDS", 0.0)
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    root = project_dir(project)
    mark_checkout(root)
    return app, project, root


def tiny(name: str = "tiny", buses: int = 1) -> pypsa.Network:
    n = pypsa.Network()
    n.name = name
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    for i in range(buses):
        n.add("Bus", f"b{i}")
    return n


def write_nc(network: pypsa.Network, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    network.export_to_netcdf(path)
    return path


def bump_mtime(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def test_dropped_in_file_converts_in_place(env) -> None:
    app, project, root = env
    write_nc(tiny("study"), root / "results" / "study.nc")
    client = TestClient(app)

    first = listing(client, project.id)
    assert first["results/study.nc"]["state"] == "converting"

    entry = settled(client, project.id, "results/study.record", "ready")
    assert entry["name"] == "study"
    assert entry["origin"] == "converted"
    assert entry["source_path"] == "results/study.nc"
    assert entry["version"]
    assert (root / "results" / "study.record").is_dir()
    assert "results/study.nc" not in listing(client, project.id)


def test_a_rewritten_source_reconverts(env) -> None:
    app, project, root = env
    source = root / "study.nc"
    write_nc(tiny(), source)
    client = TestClient(app)
    before = settled(client, project.id, "study.record", "ready")

    write_nc(tiny(buses=3), source)
    bump_mtime(source)
    assert listing(client, project.id)["study.record"]["state"] == "converting"

    def newer() -> dict | None:
        entry = listing(client, project.id).get("study.record")
        ok = entry and entry["state"] == "ready"
        return entry if ok and entry["version"] != before["version"] else None

    drained_until(
        newer, timeout=60, interval=0.3, message="record never followed source"
    )


def test_a_listing_that_finds_a_source_returns_it_converting_and_writes_nothing(
    env, db
) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)

    first = listing(client, project.id)

    assert first["study.nc"]["state"] == "converting"
    assert _verdict_count(db, project) == 0
    assert not (root / "study.record").exists()

    drain_jobs(kinds=("reconcile",))

    assert listing(client, project.id)["study.record"]["state"] == "ready"


def test_a_cutout_is_never_listed(env) -> None:
    app, project, root = env
    cutout_stub_nc(root / "cutouts" / "europe.nc")
    write_nc(tiny(), root / "net.nc")
    client = TestClient(app)

    settled(client, project.id, "net.record", "ready")
    drain_jobs(kinds=("reconcile",))

    assert all("europe" not in path for path in listing(client, project.id))


def test_a_failed_conversion_is_not_retried_until_the_file_changes(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, project, root = env
    queued: list[str] = []
    real = reconcile.convert_to_record

    def spy(source, *args, **kwargs):
        queued.append(kwargs["source_path"])
        return real(source, *args, **kwargs)

    monkeypatch.setattr(reconcile, "convert_to_record", spy)
    source = root / "bad.nc"
    write_nc(unconvertible_network(), source)
    client = TestClient(app)

    failed = settled(client, project.id, "bad.nc", "failed")
    assert "labels claimed by more than one category" in failed["error"]
    settled_count = len(queued)
    for _ in range(3):
        assert listing(client, project.id)["bad.nc"]["state"] == "failed"
    assert len(queued) == settled_count

    bump_mtime(source)
    assert listing(client, project.id)["bad.nc"]["state"] == "converting"
    assert len(queued) == settled_count
    drain_jobs(kinds=("reconcile",))
    assert len(queued) == settled_count + 1


def test_conversion_excludes_records_from_git(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "net.nc")
    client = TestClient(app)

    settled(client, project.id, "net.record", "ready")

    exclude = (root / ".git" / "info" / "exclude").read_text().splitlines()
    assert "*.record/" in exclude


def test_two_sources_for_one_record_list_one_as_failed(env) -> None:
    app, project, root = env
    n = tiny()
    write_nc(n, root / "net.nc")
    n.export_to_hdf5(root / "net.h5")
    client = TestClient(app)

    settled(client, project.id, "net.record", "ready")

    conflict = listing(client, project.id)["net.h5"]
    assert conflict["state"] == "failed"
    assert conflict["error"] == "another network file already converts to net.record"


def test_a_workflow_record_lists_as_ready_with_origin_workflow(env) -> None:
    app, project, _root = env
    add_record_network(project, "results/base.record", tiny("base"))

    entry = listing(TestClient(app), project.id)["results/base.record"]

    assert entry["state"] == "ready"
    assert entry["origin"] == "workflow"
    assert entry["run_id"] is None


def test_a_deleted_record_converts_again(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")

    shutil.rmtree(root / "study.record")

    assert listing(client, project.id)["study.nc"]["state"] == "converting"
    settled(client, project.id, "study.record", "ready")


def test_a_cutout_does_not_reserve_the_record_path(env) -> None:
    app, project, root = env
    cutout_stub_nc(root / "foo.nc")
    n = tiny()
    n.export_to_hdf5(root / "foo.h5")
    client = TestClient(app)

    settled(client, project.id, "foo.record", "ready")

    assert "foo.nc" not in listing(client, project.id)


def test_an_invalid_stamp_reconverts_instead_of_listing_as_workflow(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    before = settled(client, project.id, "study.record", "ready")

    corrupt_stamp(root / "study.record", {"unexpected": True})

    def reconverted() -> dict | None:
        entry = listing(client, project.id).get("study.record")
        ok = entry and entry["state"] == "ready" and entry["origin"] == "converted"
        return entry if ok and entry["version"] != before["version"] else None

    drained_until(reconverted, timeout=60, interval=0.3, message="stamp never replaced")


def test_losing_a_publish_race_keeps_the_winners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_nc(tiny(), tmp_path / "study.nc")
    dest = tmp_path / "study.record"
    real_rename = Path.rename

    def racing(self: Path, target: Path) -> Path:
        if self.parent.name == "staging" and not self.name.endswith(".old"):
            dest.mkdir()
            (dest / "winner").write_text("won")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", racing)
    convert_to_record(
        source,
        dest,
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path="study.nc",
        run_id=None,
        display_name="study.nc",
        replace=True,
        currency=None,
    )

    assert (dest / "winner").read_text() == "won"


def _stat_of(root: Path, rel: str) -> tuple[int, int]:
    stat = (root / rel).stat()
    return stat.st_size, stat.st_mtime_ns


def _convert_raising(
    monkeypatch: pytest.MonkeyPatch, exc: Exception | None, clock: list[float]
) -> None:
    real = reconcile.convert_to_record
    calls = {"n": 0}

    def convert(*args, **kwargs):
        calls["n"] += 1
        if exc is not None and (calls["n"] == 1 or clock[0] < 0):
            raise exc
        return real(*args, **kwargs)

    monkeypatch.setattr(reconcile, "convert_to_record", convert)


def test_a_disk_full_write_is_retried_after_the_delay_and_succeeds(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    _convert_raising(monkeypatch, OSError(28, "No space left on device"), [1.0])

    reconcile.reconcile(project, quiet=True)

    verdict = read_verdicts(db, project)["study.nc"]
    assert verdict.transient
    assert verdict.attempts == 1
    assert verdict.retry_at is not None
    assert verdict.retry_at > db_clock(db)
    early = scan.scan(db, project, live=False)
    assert [e.state for e in early.entries] == ["converting"]
    assert early.due_sources == []

    age_verdict(db, project, "study.nc")
    due = scan.scan(db, project, live=False)
    assert [e.state for e in due.entries] == ["converting"]
    assert [s.path for s in due.due_sources] == ["study.nc"]

    reconcile.reconcile(project, quiet=True)
    assert "study.nc" not in read_verdicts(db, project)
    assert (root / "study.record").is_dir()


def test_the_third_transient_failure_sticks_as_failed(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    _convert_raising(monkeypatch, OSError("disk full"), [-1.0])

    for expected in (1, 2):
        reconcile.reconcile(project, quiet=True)
        verdict = read_verdicts(db, project)["study.nc"]
        assert (verdict.transient, verdict.attempts) == (True, expected)
        age_verdict(db, project, "study.nc")
    reconcile.reconcile(project, quiet=True)

    verdict = read_verdicts(db, project)["study.nc"]
    assert not verdict.transient
    assert verdict.attempts == reconcile.MAX_CONVERSION_ATTEMPTS
    assert verdict.retry_at is None
    assert verdict.detail == "the network file could not be read"
    listed = scan.scan(db, project, live=False)
    assert [e.state for e in listed.entries] == ["failed"]
    assert listed.due_sources == []


def test_a_source_load_failure_is_permanent_and_waits_for_the_file(env, db) -> None:
    _app, project, root = env
    write_nc(unconvertible_network(), root / "bad.nc")

    reconcile.reconcile(project, quiet=True)

    verdict = read_verdicts(db, project)["bad.nc"]
    assert not verdict.transient
    assert verdict.retry_at is None
    listed = scan.scan(db, project, live=False)
    assert [e.state for e in listed.entries] == ["failed"]
    assert listed.due_sources == []


def test_losing_the_aside_step_of_a_publish_race_keeps_the_winners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_nc(tiny(), tmp_path / "study.nc")
    dest = tmp_path / "study.record"
    dest.mkdir()
    (dest / "old").write_text("old")
    real_rename = Path.rename

    def racing(self: Path, target: Path) -> Path:
        if self == dest:
            shutil.rmtree(dest)
            dest.mkdir()
            (dest / "winner").write_text("won")
            raise FileNotFoundError(dest)
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", racing)
    convert_to_record(
        source,
        dest,
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path="study.nc",
        run_id=None,
        display_name="study.nc",
        replace=True,
        currency=None,
    )

    assert (dest / "winner").read_text() == "won"


def test_an_invalid_stamp_keeps_its_parsed_fields_and_lists_with_a_name(
    env,
) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")
    (root / "study.nc").unlink()
    write_nc(tiny(), root / "kept.nc")

    corrupt_stamp(
        root / "study.record",
        {"origin": "upload", "source_size": "bad", "source_path": "kept.nc"},
    )

    entry = listing(client, project.id)["study.record"]
    assert entry["name"] == "study"
    assert entry["origin"] == "upload"


# --- the path-keyed read surface ---------------------------------------------


def url(project: Project, route: str = "") -> str:
    suffix = f"/{route}" if route else ""
    return f"/projects/{project.id}/networks{suffix}"


def add_upload(project: Project, rel: str, network: pypsa.Network) -> str:
    """An upload as the app keeps it: `rel` and its source `.nc` side by side."""
    root = project_dir(project)
    source_rel = str(PurePosixPath(rel).with_suffix(".nc"))
    source = write_nc(network, root / source_rel)
    convert_to_record(
        source,
        root / rel,
        staging_root=root / ".pypsa-app" / "staging",
        origin="upload",
        source_path=source_rel,
        run_id=None,
        display_name=f"{network.name}.nc",
        replace=False,
        currency=None,
    )
    return rel


def test_a_record_opens_through_detail_components_and_map(env) -> None:
    app, project, _root = env
    rel = add_record_network(project, "results/grid.record", sited_network())
    client = TestClient(app)

    detail = client.get(url(project, "detail"), params={"path": rel})
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["path"] == rel
    assert body["state"] == "ready"
    assert body["name"] == "grid"
    assert body["effective_role"] == "owner"
    assert body["components_count"]["Bus"] == 5
    assert body["dimensions"]["timesteps"]["count"] == 2

    comp = client.get(url(project, "components/Generator"), params={"path": rel})
    assert comp.status_code == 200, comp.text
    assert set(comp.json()["index"]) == {"wind1", "solarX"}

    geo = client.get(url(project, "map"), params={"path": rel})
    assert geo.status_code == 200, geo.text
    assert "AC" in geo.json()["carriers"]


def test_a_network_with_clashing_names_settles_as_failed(env) -> None:
    app, project, root = env
    clashing_network_file(root / "clash.nc")
    client = TestClient(app)

    failed = settled(client, project.id, "clash.nc", "failed")

    assert "labels claimed by more than one category" in failed["error"]


def test_a_custom_column_with_spaces_in_its_name_settles_as_ready(env) -> None:
    app, project, root = env
    n = tiny()
    n.add("Bus", "b1")
    n.add("Link", "l", bus0="tiny0", bus1="b1")
    # Joining the words would collide with `a_b`, so the name stays refused.
    n.links["a b"] = 1.0
    n.links["a_b"] = 2.0
    write_nc(n, root / "col.nc")
    client = TestClient(app)

    settled(client, project.id, "col.record", "ready")


def test_a_custom_column_that_is_no_record_name_settles_as_failed(env) -> None:
    app, project, root = env
    n = tiny()
    n.add("Bus", "b1")
    n.add("Link", "l", bus0="tiny0", bus1="b1")
    # `a_b` is taken, so `a b` cannot be renamed to a record name.
    n.links["a b"] = 1.0
    n.links["a_b"] = 2.0
    write_nc(n, root / "col.nc")
    client = TestClient(app)

    failed = settled(client, project.id, "col.nc", "failed")

    assert "a b" in failed["error"]


def test_an_old_layout_record_lists_stale_and_reconverts_to_a3(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")
    record = root / "study.record"
    stamp = read_stamp(record)
    assert stamp is not None
    shutil.rmtree(record)
    record.mkdir()
    old_stamp = {**stamp.model_dump(), "format": 1}
    old = {"meta": {"pypsa": {"attributes": {}}, "pypsa_app": old_stamp}}
    (record / "manifest.json").write_text(json.dumps(old))
    assert listing(client, project.id)["study.record"]["state"] == "converting"

    def reconverted() -> dict | None:
        entry = listing(client, project.id).get("study.record")
        return entry if entry and entry["state"] == "ready" else None

    drained_until(reconverted, timeout=60, interval=0.3, message="old layout kept")
    stamp = read_stamp(record)
    assert stamp is not None
    assert stamp.format == RECORD_FORMAT
    manifest = json.loads((record / "manifest.json").read_text())
    assert manifest["schema"]["meta"]["format"] == "pypsa-parquet"


@pytest.mark.parametrize(
    "route", ["detail", "components/Bus", "map", "map/sources", "export"]
)
@pytest.mark.parametrize(
    "path",
    [
        "../outside.record",
        "/etc",
        ".pypsa-app/hidden.record",
        "missing.record",
        "results",
    ],
)
def test_a_path_that_is_no_visible_record_is_404(env, route: str, path: str) -> None:
    app, project, _root = env
    add_record_network(project, "results/grid.record", sited_network())

    res = TestClient(app).get(url(project, route), params={"path": path})

    assert res.status_code == 404, res.text


def test_a_non_member_gets_404(env, db: Session) -> None:
    app, project, _root = env
    rel = add_record_network(project, "grid.record", sited_network())
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(url(project, "detail"), params={"path": rel})

    assert res.status_code == 404, res.text


def test_a_viewer_reads_but_cannot_delete(env, db: Session) -> None:
    app, project, _root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    client = TestClient(app)

    assert client.get(url(project, "detail"), params={"path": rel}).status_code == 200
    res = client.delete(url(project), params={"path": rel})

    assert res.status_code == 403, res.text


def test_deleting_an_uploaded_record_removes_it(env) -> None:
    app, project, root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    client = TestClient(app)

    res = client.delete(url(project), params={"path": rel})

    assert res.status_code == 200, res.text
    assert not (root / rel).exists()
    assert rel not in listing(client, project.id)


def test_deleting_an_upload_removes_its_source_too(env) -> None:
    app, project, root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    assert (root / "networks" / "up.nc").is_file()

    res = TestClient(app).delete(url(project), params={"path": rel})

    assert res.status_code == 200, res.text
    assert not (root / rel).exists()
    assert not (root / "networks" / "up.nc").exists()


def test_touching_an_uploaded_source_reconverts_it_and_keeps_it_deletable(env) -> None:
    app, project, root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    client = TestClient(app)
    before = settled(client, project.id, rel, "ready")
    assert before["origin"] == "upload"

    bump_mtime(root / "networks" / "up.nc")
    assert listing(client, project.id)[rel]["state"] == "converting"

    def newer() -> dict | None:
        entry = listing(client, project.id).get(rel)
        ok = entry and entry["state"] == "ready"
        return entry if ok and entry["version"] != before["version"] else None

    entry = drained_until(
        newer, timeout=60, interval=0.3, message="upload never reconverted"
    )
    assert entry["origin"] == "upload"
    assert client.delete(url(project), params={"path": rel}).status_code == 200
    assert not (root / "networks" / "up.nc").exists()


def test_a_stamp_of_an_older_format_reconverts(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    before = settled(client, project.id, "study.record", "ready")

    current = read_stamp(root / "study.record")
    assert current is not None
    corrupt_stamp(
        root / "study.record", {**current.model_dump(), "format": RECORD_FORMAT - 1}
    )

    def reconverted() -> dict | None:
        entry = listing(client, project.id).get("study.record")
        ok = entry and entry["state"] == "ready"
        return entry if ok and entry["version"] != before["version"] else None

    drained_until(reconverted, timeout=60, interval=0.3, message="old format kept")
    stamp = read_stamp(root / "study.record")
    assert stamp is not None
    assert stamp.format == RECORD_FORMAT


def test_a_placed_upload_source_is_invisible_until_published(env) -> None:
    app, project, root = env
    staged = write_nc(tiny("up"), root / ".pypsa-app" / "uploads" / "x" / "up.nc")
    client = TestClient(app)

    placed = place_upload_source(project, staged, "networks/up.nc", link=True)

    assert placed.is_file()
    assert scan_networks(project).sources == []
    # Only the staged file's own "converting" entry shows, not the placed copy.
    entries = listing(client, project.id)
    assert {path: e["state"] for path, e in entries.items()} == {
        "networks/up.nc": "converting"
    }
    assert not (root / "networks" / "up.nc").exists()

    publish_upload_source(project, placed, "networks/up.nc", "networks/up.record")

    assert not placed.exists()
    assert [s.path for s in scan_networks(project).sources] == ["networks/up.nc"]


def test_a_non_dict_stamp_with_an_existing_source_is_not_swept(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")
    corrupt_stamp(root / "study.record", ["not", "a", "stamp"])

    listing(client, project.id)

    assert (root / "study.record").is_dir()
    settled(client, project.id, "study.record", "ready")
    stamp = read_stamp(root / "study.record")
    assert stamp is not None
    assert stamp.format == RECORD_FORMAT
    assert stamp.source_path == "study.nc"


def test_deleting_a_converted_source_drops_its_record_and_verdict(env, db) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")
    (root / "bad.nc").write_bytes(b"not a network")
    set_verdict(
        db,
        project,
        "bad.nc",
        NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.NOT_NETWORK),
    )
    (root / "bad.nc").unlink()
    (root / "study.nc").unlink()

    assert "study.record" not in listing(client, project.id)
    drain_jobs(kinds=("reconcile",))

    assert not (root / "study.record").exists()
    assert read_verdicts(db, project) == {}


def test_a_workflow_record_survives_the_orphan_cleanup(env) -> None:
    app, project, root = env
    add_record_network(project, "results/base.record", tiny("base"))
    client = TestClient(app)

    assert "results/base.record" in listing(client, project.id)
    assert "results/base.record" in listing(client, project.id)

    assert (root / "results" / "base.record").is_dir()


def test_orphan_cleanup_drops_nothing_while_a_run_is_live(env, db: Session) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")
    (root / "study.nc").unlink()
    add_live_run(db, project, RunStatus.RUNNING)

    assert "study.record" not in listing(client, project.id)
    drain_jobs(kinds=("reconcile",))
    assert (root / "study.record").is_dir()

    db.execute(delete(Run))
    db.commit()
    assert "study.record" not in listing(client, project.id)
    drain_jobs(kinds=("reconcile",))
    assert not (root / "study.record").exists()


def test_deleting_a_converted_record_is_409(env) -> None:
    app, project, root = env
    write_nc(tiny("study"), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")

    res = client.delete(url(project), params={"path": "study.record"})

    assert res.status_code == 409, res.text
    assert (root / "study.record").is_dir()


def test_deleting_a_workflow_record_is_409(env) -> None:
    app, project, root = env
    rel = add_record_network(project, "results/grid.record", sited_network())

    res = TestClient(app).delete(url(project), params={"path": rel})

    assert res.status_code == 409, res.text
    assert (root / rel).is_dir()


def test_deleting_a_missing_record_is_404(env) -> None:
    app, project, _root = env

    res = TestClient(app).delete(url(project), params={"path": "nope.record"})

    assert res.status_code == 404, res.text


def _upload_record(project: Project, root: Path) -> str:
    """A published upload record with its source beside it, as an upload leaves them."""
    source = write_nc(tiny("up"), root / "networks" / "up.nc")
    convert_to_record(
        source,
        root / "networks" / "up.record",
        staging_root=root / ".pypsa-app" / "staging",
        origin="upload",
        source_path="networks/up.nc",
        run_id=None,
        display_name="up.nc",
        replace=False,
        currency=None,
    )
    return "networks/up.nc"


def test_a_transient_failure_keeps_an_upload_an_upload_across_the_retry(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    source_rel = _upload_record(project, root)
    bump_mtime(root / source_rel)
    _convert_raising(monkeypatch, OSError(28, "No space left on device"), [1.0])

    reconcile.reconcile(project, quiet=True)

    assert not (root / "networks" / "up.record").exists()
    assert read_verdicts(db, project)[source_rel].origin is SourceOrigin.UPLOAD
    age_verdict(db, project, source_rel)
    reconcile.reconcile(project, quiet=True)
    stamp = read_stamp(root / "networks" / "up.record")
    assert stamp is not None
    assert stamp.origin == "upload"


def test_the_retry_note_shows_only_while_a_failure_is_transient(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    _convert_raising(monkeypatch, OSError("disk full"), [-1.0])

    reconcile.reconcile(project, quiet=True)
    assert read_verdicts(db, project)["study.nc"].detail.endswith("will be retried")
    for _ in range(reconcile.MAX_CONVERSION_ATTEMPTS - 1):
        age_verdict(db, project, "study.nc")
        reconcile.reconcile(project, quiet=True)

    assert "retried" not in read_verdicts(db, project)["study.nc"].detail


def test_a_fresh_record_is_not_swept_as_an_orphan(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    monkeypatch.setattr(scan, "ORPHAN_GRACE_SECONDS", 60.0)
    source_rel = _upload_record(project, root)
    (root / source_rel).unlink()

    assert scan.scan(db, project, live=False).orphans == []

    monkeypatch.setattr(scan, "ORPHAN_GRACE_SECONDS", 0.0)
    assert scan.scan(db, project, live=False).orphans == ["networks/up.record"]


def test_discarding_an_orphan_keeps_a_record_whose_source_reappeared(env) -> None:
    _app, project, root = env
    source_rel = _upload_record(project, root)

    discard_orphan_record(project, "networks/up.record")

    assert (root / source_rel).is_file()
    assert (root / "networks" / "up.record").is_dir()
    (root / source_rel).unlink()
    discard_orphan_record(project, "networks/up.record")
    assert not (root / "networks" / "up.record").exists()


def test_a_failing_orphan_removal_is_logged_not_raised(
    env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _app, project, root = env
    source_rel = _upload_record(project, root)
    (root / source_rel).unlink()

    def deny(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(shutil, "rmtree", deny)

    discard_orphan_record(project, "networks/up.record")

    assert "Orphan record could not be removed" in caplog.text


def test_publishing_never_overwrites_a_file_that_appeared_meanwhile(env) -> None:
    _app, project, root = env
    staged = write_nc(tiny("up"), root / ".pypsa-app" / "uploads" / "x" / "up.nc")
    placed = place_upload_source(project, staged, "networks/up.nc", link=True)
    record = root / "networks" / "up.record"
    convert_to_record(
        placed,
        record,
        staging_root=root / ".pypsa-app" / "staging",
        origin="upload",
        source_path="networks/up.nc",
        run_id=None,
        display_name="up.nc",
        replace=False,
        currency=None,
    )
    (root / "networks" / "up.nc").write_bytes(b"theirs")

    with pytest.raises(FileExistsError):
        publish_upload_source(project, placed, "networks/up.nc", "networks/up.record")

    assert (root / "networks" / "up.nc").read_bytes() == b"theirs"
    assert not placed.exists()
    assert not record.exists()


def test_a_failed_publish_takes_the_placed_source_and_record_with_it(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    source = write_nc(tiny("up"), root / "networks" / ".hidden-up.nc")
    convert_to_record(
        source,
        root / "networks" / "up.record",
        staging_root=root / ".pypsa-app" / "staging",
        origin="upload",
        source_path="networks/up.nc",
        run_id=None,
        display_name="up.nc",
        replace=False,
        currency=None,
    )

    def boom(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "link", boom)

    with pytest.raises(PermissionError):
        publish_upload_source(project, source, "networks/up.nc", "networks/up.record")

    assert not source.exists()
    assert not (root / "networks" / "up.record").exists()


def test_the_kernel_classifies_a_full_disk_as_transient(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.workdir import record as kernel_record

    _app, _project, root = env
    source = write_nc(tiny(), root / "study.nc")

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(kernel_record, "write_network_record", full)

    with pytest.raises(UnavailableError):
        convert_to_record(
            source,
            root / "study.record",
            staging_root=root / ".pypsa-app" / "staging",
            origin="converted",
            source_path="study.nc",
            run_id=None,
            display_name="study.nc",
            replace=True,
            currency=None,
        )
    assert not (root / "study.record").exists()
    assert list((root / ".pypsa-app" / "staging").iterdir()) == []


def test_the_kernel_refuses_an_existing_dest_without_replace(env) -> None:
    _app, _project, root = env
    source = write_nc(tiny(), root / "study.nc")
    (root / "study.record").mkdir()

    with pytest.raises(FileExistsError):
        convert_to_record(
            source,
            root / "study.record",
            staging_root=root / ".pypsa-app" / "staging",
            origin="upload",
            source_path="study.nc",
            run_id=None,
            display_name="study.nc",
            replace=False,
            currency=None,
        )


def test_a_record_is_current_right_after_an_upload_publishes(env, db) -> None:
    _app, project, root = env
    _upload_record(project, root)

    listed = scan.scan(db, project, live=False)

    assert listed.due_sources == []
    assert [e.state for e in listed.entries] == ["ready"]


def test_export_response_leaves_no_temp_file_when_the_write_fails(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, project, _root = env
    add_record_network(project, "results/grid.record", sited_network())
    scratch = tmp_path / "scratch"

    def boom(self: pypsa.Network, *_args: object, **_kwargs: object) -> None:
        msg = "disk full"
        raise RuntimeError(msg)

    monkeypatch.setattr(pypsa.Network, "export_to_netcdf", boom)

    with pytest.raises(RuntimeError, match="disk full"):
        export.export_response(
            require_network(project, "results/grid.record"),
            "results/grid.record",
            scratch_dir=scratch,
        )

    assert not list(scratch.iterdir())


def test_export_response_leaves_no_temp_file_when_the_response_fails(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, project, _root = env
    add_record_network(project, "results/grid.record", sited_network())
    scratch = tmp_path / "scratch"

    def boom(*_args: object, **_kwargs: object) -> None:
        msg = "no response"
        raise RuntimeError(msg)

    monkeypatch.setattr(export, "FileResponse", boom)

    with pytest.raises(RuntimeError, match="no response"):
        export.export_response(
            require_network(project, "results/grid.record"),
            "results/grid.record",
            scratch_dir=scratch,
        )

    assert not list(scratch.iterdir())


def test_workdir_listing_of_the_root_reports_the_empty_path(env, db) -> None:
    _app, project, root = env
    (root / "results").mkdir()

    listed = workdir_listing(db, project, "")

    assert listed.path == ""
    assert [entry.path for entry in listed.entries] == ["results"]


def _verdict_count(db: Session, project: Project) -> int:
    return len(read_verdicts(db, project))


def test_a_failed_conversions_attempts_and_retry_survive_a_second_listing(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    _convert_raising(monkeypatch, OSError("disk full"), [1.0])
    reconcile.reconcile(project, quiet=True)
    before = read_verdicts(db, project)["study.nc"]

    scan.scan(db, project, live=False)

    after = read_verdicts(db, project)["study.nc"]
    assert (after.attempts, after.retry_at) == (before.attempts, before.retry_at)
    assert after.attempts == 1
    assert after.retry_at is not None


def test_a_changed_stat_is_judged_again(env, db) -> None:
    _app, project, root = env
    cutout_stub_nc(root / "cutout.nc")
    reconcile.reconcile(project)
    old = read_verdicts(db, project)["cutout.nc"]
    assert old.kind is VerdictKind.NOT_NETWORK

    bump_mtime(root / "cutout.nc")
    reconcile.reconcile(project)

    new = read_verdicts(db, project)["cutout.nc"]
    assert new.kind is VerdictKind.NOT_NETWORK
    assert new.mtime_ns != old.mtime_ns
    assert _verdict_count(db, project) == 1


def test_pruning_keeps_only_the_named_sources(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))
    for path in ("a.nc", "b.nc"):
        set_verdict(
            engine_db,
            project,
            path,
            NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.NOT_NETWORK),
        )

    prune_verdicts(engine_db, project, {"a.nc"})
    assert set(read_verdicts(engine_db, project)) == {"a.nc"}

    prune_verdicts(engine_db, project, set())
    assert read_verdicts(engine_db, project) == {}


def test_a_refused_conditional_write_leaves_the_stored_row(
    engine_db: Session,
) -> None:
    project = add_project(engine_db, add_user(engine_db))
    set_verdict(
        engine_db,
        project,
        "a.nc",
        NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.FAILED, attempts=1),
    )

    set_verdict(
        engine_db,
        project,
        "a.nc",
        NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.FAILED, attempts=2),
        only_if=lambda stored: stored is None,
    )

    assert read_verdicts(engine_db, project)["a.nc"].attempts == 1
