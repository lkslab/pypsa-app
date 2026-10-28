"""A project's networks are the datarecord directories its workdir holds.

Drives the listing route: files dropped into a workdir convert into records
next to them, and the listing is the only view of that.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from pypsa_app.backend.api.routes.project_networks import router
from pypsa_app.backend.kernel.record import (
    _STAMP_KEY,
    RECORD_FORMAT,
    convert_to_record,
    read_stamp,
)
from pypsa_app.backend.kernel.workdir import (
    SourceVerdict,
    discard_orphan_record,
    place_upload_source,
    project_dir,
    publish_upload_source,
    read_network_state,
    scan_networks,
    set_source_verdict,
)
from pypsa_app.backend.models import ProjectRole, Run, RunStatus, TaskStatus, User
from pypsa_app.backend.services.networks import export, store
from pypsa_app.backend.services.projects.workdir import workdir_listing
from pypsa_app.backend.tasks import conversions, short_tasks
from tests.helpers.git import mark_checkout
from tests.helpers.jobs import drain_jobs
from tests.helpers.networks import (
    add_record_network,
    clashing_network_file,
    cutout_stub_nc,
    dtype_clash_network,
    sited_network,
)
from tests.helpers.users import add_member, add_project, add_user, authenticate_as
from tests.helpers.waiting import wait_for as _wait_for
from tests.helpers.workdir import add_live_run

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def wait_for(check, **kwargs):
    """``wait_for`` that runs the queued conversions before each check."""

    def drained():
        drain_jobs()
        return check()

    return _wait_for(drained, **kwargs)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((router, "/projects"))


@pytest.fixture
def env(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> tuple[FastAPI, Project, Path]:
    # Records here are written a moment before the sweep looks at them.
    monkeypatch.setattr(store, "ORPHAN_GRACE_SECONDS", 0.0)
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


def listing(client: TestClient, project: Project) -> dict[str, dict]:
    res = client.get(f"/projects/{project.id}/networks")
    assert res.status_code == 200, res.text
    return {e["path"]: e for e in res.json()["data"]}


def settled(client: TestClient, project: Project, path: str, state: str) -> dict:
    def check() -> dict | None:
        entry = listing(client, project).get(path)
        return entry if entry and entry["state"] == state else None

    return wait_for(
        check, timeout=60, interval=0.3, message=f"{path} never reached {state}"
    )


def bump_mtime(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def test_dropped_in_file_converts_in_place(env) -> None:
    app, project, root = env
    write_nc(tiny("study"), root / "results" / "study.nc")
    client = TestClient(app)

    first = listing(client, project)
    assert first["results/study.nc"]["state"] == "converting"

    entry = settled(client, project, "results/study.record", "ready")
    assert entry["name"] == "study"
    assert entry["origin"] == "converted"
    assert entry["source_path"] == "results/study.nc"
    assert entry["version"]
    assert (root / "results" / "study.record").is_dir()
    assert "results/study.nc" not in listing(client, project)


def test_a_rewritten_source_reconverts(env) -> None:
    app, project, root = env
    source = root / "study.nc"
    write_nc(tiny(), source)
    client = TestClient(app)
    before = settled(client, project, "study.record", "ready")

    write_nc(tiny(buses=3), source)
    bump_mtime(source)
    assert listing(client, project)["study.record"]["state"] == "converting"

    def newer() -> dict | None:
        entry = listing(client, project).get("study.record")
        ok = entry and entry["state"] == "ready"
        return entry if ok and entry["version"] != before["version"] else None

    wait_for(newer, timeout=60, interval=0.3, message="record never followed source")


def test_a_cutout_is_never_listed(env) -> None:
    app, project, root = env
    cutout_stub_nc(root / "cutouts" / "europe.nc")
    write_nc(tiny(), root / "net.nc")
    client = TestClient(app)

    settled(client, project, "net.record", "ready")

    assert all("europe" not in path for path in listing(client, project))


def test_a_failed_conversion_is_not_retried_until_the_file_changes(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, project, root = env
    queued: list[str] = []
    real = conversions.enqueue_task

    def spy(db, **kwargs):
        queued.append(kwargs["payload"]["source_path"])
        return real(db, **kwargs)

    monkeypatch.setattr(conversions, "enqueue_task", spy)
    source = root / "bad.nc"
    write_nc(dtype_clash_network(), source)
    client = TestClient(app)

    failed = settled(client, project, "bad.nc", "failed")
    assert "voltage" in failed["error"]
    settled_count = len(queued)
    for _ in range(3):
        assert listing(client, project)["bad.nc"]["state"] == "failed"
    assert len(queued) == settled_count

    bump_mtime(source)
    assert listing(client, project)["bad.nc"]["state"] == "converting"
    assert len(queued) == settled_count + 1


def test_conversion_excludes_records_from_git(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "net.nc")
    client = TestClient(app)

    settled(client, project, "net.record", "ready")

    exclude = (root / ".git" / "info" / "exclude").read_text().splitlines()
    assert "*.record/" in exclude


def test_two_sources_for_one_record_list_one_as_failed(env) -> None:
    app, project, root = env
    n = tiny()
    write_nc(n, root / "net.nc")
    n.export_to_hdf5(root / "net.h5")
    client = TestClient(app)

    settled(client, project, "net.record", "ready")

    conflict = listing(client, project)["net.h5"]
    assert conflict["state"] == "failed"
    assert conflict["error"] == "another network file already converts to net.record"


def test_a_workflow_record_lists_as_ready_with_origin_workflow(env) -> None:
    app, project, _root = env
    add_record_network(project, "results/base.record", tiny("base"))

    entry = listing(TestClient(app), project)["results/base.record"]

    assert entry["state"] == "ready"
    assert entry["origin"] == "workflow"
    assert entry["run_id"] is None


def test_a_deleted_record_converts_again(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project, "study.record", "ready")

    shutil.rmtree(root / "study.record")

    assert listing(client, project)["study.nc"]["state"] == "converting"
    settled(client, project, "study.record", "ready")


def test_a_cutout_does_not_reserve_the_record_path(env) -> None:
    app, project, root = env
    cutout_stub_nc(root / "foo.nc")
    n = tiny()
    n.export_to_hdf5(root / "foo.h5")
    client = TestClient(app)

    settled(client, project, "foo.record", "ready")

    assert "foo.nc" not in listing(client, project)


def test_an_invalid_stamp_reconverts_instead_of_listing_as_workflow(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    before = settled(client, project, "study.record", "ready")

    manifest = root / "study.record" / "manifest.json"
    data = json.loads(manifest.read_text())
    data["meta"][_STAMP_KEY] = {"unexpected": True}
    manifest.write_text(json.dumps(data))

    def reconverted() -> dict | None:
        entry = listing(client, project).get("study.record")
        ok = entry and entry["state"] == "ready" and entry["origin"] == "converted"
        return entry if ok and entry["version"] != before["version"] else None

    wait_for(reconverted, timeout=60, interval=0.3, message="stamp never replaced")


def test_a_corrupt_state_file_is_read_as_empty(env) -> None:
    _app, project, root = env
    state = root / ".pypsa-app" / "network-state.json"
    state.parent.mkdir(exist_ok=True)
    state.write_text("[1, 2")
    assert read_network_state(project) == {}
    state.write_text("[]")
    assert read_network_state(project) == {}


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
    )

    assert (dest / "winner").read_text() == "won"


def test_a_conversion_that_dies_without_a_verdict_is_retried_then_fails(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, project, root = env

    def boom(*_args, **_kwargs) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(short_tasks, "convert_project_source", boom)
    monkeypatch.setattr(store, "CONVERSION_RETRY_DELAYS", (0.0, 0.0))
    keys: list[str] = []
    real = conversions.enqueue_task

    def spy(db, **kwargs):
        keys.append(kwargs["idempotency_key"])
        return real(db, **kwargs)

    monkeypatch.setattr(conversions, "enqueue_task", spy)
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)

    def final() -> dict | None:
        entry = listing(client, project).get("study.nc")
        return entry if entry and entry["state"] == "failed" else None

    failed = wait_for(final, timeout=120, interval=0.3, message="never failed")
    assert failed["error"] == "conversion did not complete"
    assert len(set(keys)) == store.MAX_CONVERSION_ATTEMPTS
    settled_count = len(keys)
    assert listing(client, project)["study.nc"]["state"] == "failed"
    assert len(keys) == settled_count


def _stat_of(root: Path, rel: str) -> tuple[int, int]:
    stat = (root / rel).stat()
    return stat.st_size, stat.st_mtime_ns


def _convert_raising(
    monkeypatch: pytest.MonkeyPatch, exc: Exception | None, clock: list[float]
) -> None:
    real = store.convert_to_record
    calls = {"n": 0}

    def convert(*args, **kwargs):
        calls["n"] += 1
        if exc is not None and (calls["n"] == 1 or clock[0] < 0):
            raise exc
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "convert_to_record", convert)


def test_a_disk_full_write_is_retried_after_the_delay_and_succeeds(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    clock = [1000.0]
    monkeypatch.setattr(store.time, "time", lambda: clock[0])
    _convert_raising(monkeypatch, OSError(28, "No space left on device"), clock)

    store.convert_project_source(project, "study.nc")

    verdict = read_network_state(project)["study.nc"]
    assert verdict.transient
    assert verdict.attempts == 1
    assert verdict.retry_at == 1000.0 + store.CONVERSION_RETRY_DELAYS[0]
    early = store.scan_project_networks(project, live=False)
    assert [e.state for e in early.entries] == ["converting"]
    assert early.to_queue == []

    clock[0] = verdict.retry_at
    due = store.scan_project_networks(project, live=False)
    assert [e.state for e in due.entries] == ["converting"]
    assert [s.path for s in due.to_queue] == ["study.nc"]

    store.convert_project_source(project, "study.nc")
    assert "study.nc" not in read_network_state(project)
    assert (root / "study.record").is_dir()


def test_the_third_transient_failure_sticks_as_failed(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    clock = [0.0]
    monkeypatch.setattr(store.time, "time", lambda: clock[0])
    _convert_raising(monkeypatch, OSError("disk full"), [-1.0])

    for expected in (1, 2):
        store.convert_project_source(project, "study.nc")
        verdict = read_network_state(project)["study.nc"]
        assert (verdict.transient, verdict.attempts) == (True, expected)
    store.convert_project_source(project, "study.nc")

    verdict = read_network_state(project)["study.nc"]
    assert not verdict.transient
    assert verdict.attempts == store.MAX_CONVERSION_ATTEMPTS
    assert verdict.retry_at is None
    assert verdict.detail == "the network file could not be read"
    listed = store.scan_project_networks(project, live=False)
    assert [e.state for e in listed.entries] == ["failed"]
    assert listed.to_queue == []


def test_a_source_load_failure_is_permanent_and_waits_for_the_file(env) -> None:
    _app, project, root = env
    write_nc(dtype_clash_network(), root / "bad.nc")

    store.convert_project_source(project, "bad.nc")

    verdict = read_network_state(project)["bad.nc"]
    assert not verdict.transient
    assert verdict.retry_at is None
    listed = store.scan_project_networks(project, live=False)
    assert [e.state for e in listed.entries] == ["failed"]
    assert listed.to_queue == []


def test_an_interrupted_conversion_is_retried(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    monkeypatch.setattr(store.time, "time", lambda: 50.0)
    source = store.scan_project_networks(project, live=False).to_queue[0]

    store.mark_interrupted(project, source)

    verdict = read_network_state(project)["study.nc"]
    assert verdict.transient
    assert verdict.detail == f"{store.INTERRUPTED_DETAIL}; it will be retried"
    assert verdict.retry_at == 50.0 + store.CONVERSION_RETRY_DELAYS[0]
    monkeypatch.setattr(store.time, "time", lambda: verdict.retry_at)
    due = store.scan_project_networks(project, live=False)
    assert [s.path for s in due.to_queue] == ["study.nc"]


def test_the_queue_key_changes_per_attempt(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    source = store.scan_project_networks(project, live=False).to_queue[0]
    keys: list[str] = []

    def fake(_project, _source, key):
        keys.append(key)
        return uuid.uuid4(), TaskStatus.QUEUED

    monkeypatch.setattr(conversions, "_enqueue_convert", fake)
    asyncio.run(conversions._queue(project, [source]))
    set_source_verdict(
        project,
        "study.nc",
        SourceVerdict(
            size=source.size,
            mtime_ns=source.mtime_ns,
            kind="failed",
            transient=True,
            attempts=1,
            retry_at=0.0,
        ),
    )
    asyncio.run(conversions._queue(project, [source]))

    assert keys[0] != keys[1]


def test_the_queue_key_of_a_long_path_fits_the_column(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from pypsa_app.backend.kernel.workdir import ScannedSource

    _app, project, _root = env
    source = ScannedSource(
        path="d/" * 200 + "study.nc",
        size=1,
        mtime_ns=2**62,
        record="d/" * 200 + "study.record",
    )
    keys: list[str] = []
    statuses = iter([TaskStatus.SUCCEEDED, TaskStatus.SUCCEEDED, TaskStatus.QUEUED])

    def fake(_project, _source, key):
        keys.append(key)
        return uuid.uuid4(), next(statuses)

    monkeypatch.setattr(conversions, "_enqueue_convert", fake)
    asyncio.run(conversions._queue(project, [source]))

    assert len(keys) == 3
    assert len(set(keys)) == 3
    assert all(k.startswith("network-convert:") and len(k) <= 255 for k in keys)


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
    )

    assert (dest / "winner").read_text() == "won"


def test_an_invalid_stamp_keeps_its_parsed_fields_and_lists_with_a_name(
    env,
) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project, "study.record", "ready")
    (root / "study.nc").unlink()
    write_nc(tiny(), root / "kept.nc")

    manifest = root / "study.record" / "manifest.json"
    data = json.loads(manifest.read_text())
    data["meta"][_STAMP_KEY] = {
        "origin": "upload",
        "source_size": "bad",
        "source_path": "kept.nc",
    }
    manifest.write_text(json.dumps(data))

    entry = listing(client, project)["study.record"]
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
    assert body["rename_note"] is None

    comp = client.get(url(project, "components/Generator"), params={"path": rel})
    assert comp.status_code == 200, comp.text
    assert set(comp.json()["index"]) == {"wind1", "solarX"}

    geo = client.get(url(project, "map"), params={"path": rel})
    assert geo.status_code == 200, geo.text
    assert "AC" in geo.json()["carriers"]


def test_detail_carries_the_conversions_rename_note(env) -> None:
    app, project, root = env
    clashing_network_file(root / "clash.nc")
    client = TestClient(app)
    settled(client, project, "clash.record", "ready")

    res = client.get(url(project, "detail"), params={"path": "clash.record"})

    assert res.status_code == 200, res.text
    assert "suffixed" in res.json()["rename_note"]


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
    assert rel not in listing(client, project)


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
    before = settled(client, project, rel, "ready")
    assert before["origin"] == "upload"

    bump_mtime(root / "networks" / "up.nc")
    assert listing(client, project)[rel]["state"] == "converting"

    def newer() -> dict | None:
        entry = listing(client, project).get(rel)
        ok = entry and entry["state"] == "ready"
        return entry if ok and entry["version"] != before["version"] else None

    entry = wait_for(
        newer, timeout=60, interval=0.3, message="upload never reconverted"
    )
    assert entry["origin"] == "upload"
    assert client.delete(url(project), params={"path": rel}).status_code == 200
    assert not (root / "networks" / "up.nc").exists()


def test_a_stamp_of_an_older_format_reconverts(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    before = settled(client, project, "study.record", "ready")

    manifest = root / "study.record" / "manifest.json"
    data = json.loads(manifest.read_text())
    data["meta"][_STAMP_KEY]["format"] = RECORD_FORMAT - 1
    manifest.write_text(json.dumps(data))

    def reconverted() -> dict | None:
        entry = listing(client, project).get("study.record")
        ok = entry and entry["state"] == "ready"
        return entry if ok and entry["version"] != before["version"] else None

    wait_for(reconverted, timeout=60, interval=0.3, message="old format kept")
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
    assert listing(client, project) == {}
    assert not (root / "networks" / "up.nc").exists()

    publish_upload_source(project, placed, "networks/up.nc", "networks/up.record")

    assert not placed.exists()
    assert [s.path for s in scan_networks(project).sources] == ["networks/up.nc"]


def test_a_workflows_resources_are_inputs_not_sources(env) -> None:
    """pypsa-eur's `resources/<run>/networks/` holds the base network the grid
    map draws and the clustered and composed networks before the solve; the
    scan offers none of them for conversion, while the same names elsewhere
    still convert and a result network always does."""
    _, project, root = env
    write_nc(tiny("base"), root / "resources" / "demo" / "networks" / "base.nc")
    write_nc(tiny("base"), root / "networks" / "base.nc")
    write_nc(tiny("composed"), root / "resources" / "demo" / "networks" / "composed.nc")
    write_nc(tiny("composed"), root / "results" / "demo" / "networks" / "solved.nc")

    assert [s.path for s in scan_networks(project).sources] == [
        "networks/base.nc",
        "results/demo/networks/solved.nc",
    ]


def test_a_source_named_by_its_run_lists_under_that_name(env) -> None:
    """A bundle run names each scenario's solved network after the scenario
    (`names`); any other record keeps its network's own name."""
    app, project, root = env
    write_nc(tiny("solved"), root / "results" / "s1" / "networks" / "solved.nc")
    write_nc(tiny("solved"), root / "results" / "s2" / "networks" / "solved.nc")

    store.convert_due(project, names={"results/s1/networks/solved.nc": "hourly-90"})

    by_path = listing(TestClient(app), project)
    assert by_path["results/s1/networks/solved.record"]["name"] == "hourly-90"
    assert by_path["results/s2/networks/solved.record"]["name"] == "solved"


def test_a_runs_record_carries_its_role(env, db: Session) -> None:
    """Among a run's records, the one the run named after its scenario is the
    scenario network and the one keeping its file's name an intermediate; a
    record no run produced has no role."""
    app, project, root = env
    run = add_live_run(db, project, RunStatus.COMPLETED)
    write_nc(tiny("solved"), root / "results" / "s1" / "cfe" / "solved.nc")
    write_nc(tiny("solved"), root / "results" / "s1" / "networks" / "solved.nc")
    add_record_network(project, "results/base.record", tiny("base"))

    store.convert_due(project, run=run, names={"results/s1/cfe/solved.nc": "hourly-90"})

    by_path = listing(TestClient(app), project)
    scenario = by_path["results/s1/cfe/solved.record"]
    assert (scenario["run_id"], scenario["role"]) == (str(run.id), "scenario")
    base = by_path["results/s1/networks/solved.record"]
    assert (base["run_id"], base["role"]) == (str(run.id), "intermediate")
    assert by_path["results/base.record"]["role"] is None


def test_a_pathways_horizons_are_scenario_networks(env, db: Session) -> None:
    """A run that names its horizon networks after their files (`solved_2030`)
    still makes them scenario networks: the name the run stamps decides the
    role, not whether it differs from the file's."""
    app, project, root = env
    run = add_live_run(db, project, RunStatus.COMPLETED)
    for year in (2030, 2040):
        write_nc(tiny("solved"), root / "results" / "s" / f"solved_{year}.nc")

    store.convert_due(
        project,
        run=run,
        names={
            "results/s/solved_2030.nc": "solved_2030",
            "results/s/solved_2040.nc": "solved_2040",
        },
    )

    by_path = listing(TestClient(app), project)
    for year in (2030, 2040):
        entry = by_path[f"results/s/solved_{year}.record"]
        assert (entry["name"], entry["role"]) == (f"solved_{year}", "scenario")


def test_a_non_dict_stamp_with_an_existing_source_is_not_swept(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project, "study.record", "ready")
    manifest = root / "study.record" / "manifest.json"
    data = json.loads(manifest.read_text())
    data["meta"][_STAMP_KEY] = ["not", "a", "stamp"]
    manifest.write_text(json.dumps(data))

    listing(client, project)

    assert (root / "study.record").is_dir()
    settled(client, project, "study.record", "ready")
    stamp = read_stamp(root / "study.record")
    assert stamp is not None
    assert stamp.format == RECORD_FORMAT
    assert stamp.source_path == "study.nc"


def test_deleting_a_converted_source_drops_its_record_and_verdict(env) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project, "study.record", "ready")
    (root / "bad.nc").write_bytes(b"not a network")
    set_source_verdict(
        project, "bad.nc", SourceVerdict(size=1, mtime_ns=1, kind="not_network")
    )
    (root / "bad.nc").unlink()
    (root / "study.nc").unlink()

    assert "study.record" not in listing(client, project)

    assert not (root / "study.record").exists()
    assert read_network_state(project) == {}


def test_a_workflow_record_survives_the_orphan_cleanup(env) -> None:
    app, project, root = env
    add_record_network(project, "results/base.record", tiny("base"))
    client = TestClient(app)

    assert "results/base.record" in listing(client, project)
    assert "results/base.record" in listing(client, project)

    assert (root / "results" / "base.record").is_dir()


def test_orphan_cleanup_drops_nothing_while_a_run_is_live(env, db: Session) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    settled(client, project, "study.record", "ready")
    (root / "study.nc").unlink()
    add_live_run(db, project, RunStatus.RUNNING)

    assert "study.record" not in listing(client, project)
    assert (root / "study.record").is_dir()

    db.execute(delete(Run))
    db.commit()
    assert "study.record" not in listing(client, project)
    assert not (root / "study.record").exists()


def test_deleting_a_converted_record_is_409(env) -> None:
    app, project, root = env
    write_nc(tiny("study"), root / "study.nc")
    client = TestClient(app)
    settled(client, project, "study.record", "ready")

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
    )
    return "networks/up.nc"


def test_a_transient_failure_keeps_an_upload_an_upload_across_the_retry(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    source_rel = _upload_record(project, root)
    bump_mtime(root / source_rel)
    _convert_raising(monkeypatch, OSError(28, "No space left on device"), [1.0])

    store.convert_project_source(project, source_rel)

    assert not (root / "networks" / "up.record").exists()
    assert read_network_state(project)[source_rel].origin == "upload"
    store.convert_project_source(project, source_rel)
    stamp = read_stamp(root / "networks" / "up.record")
    assert stamp is not None
    assert stamp.origin == "upload"


def test_the_retry_note_shows_only_while_a_failure_is_transient(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    write_nc(tiny(), root / "study.nc")
    _convert_raising(monkeypatch, OSError("disk full"), [-1.0])

    store.convert_project_source(project, "study.nc")
    assert read_network_state(project)["study.nc"].detail.endswith("will be retried")
    for _ in range(store.MAX_CONVERSION_ATTEMPTS - 1):
        store.convert_project_source(project, "study.nc")

    assert "retried" not in read_network_state(project)["study.nc"].detail


def test_a_verdict_write_conditional_on_the_stored_state_is_skipped_when_it_moved(
    env,
) -> None:
    _app, project, _root = env
    first = SourceVerdict(size=1, mtime_ns=1, kind="failed", attempts=1)
    set_source_verdict(project, "a.nc", first)

    set_source_verdict(
        project,
        "a.nc",
        SourceVerdict(size=1, mtime_ns=1, kind="failed", attempts=2),
        only_if=lambda stored: stored is None,
    )

    assert read_network_state(project)["a.nc"] == first


def test_a_fresh_record_is_not_swept_as_an_orphan(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    monkeypatch.setattr(store, "ORPHAN_GRACE_SECONDS", 60.0)
    source_rel = _upload_record(project, root)
    (root / source_rel).unlink()

    assert store.scan_project_networks(project, live=False).orphans == []

    monkeypatch.setattr(store, "ORPHAN_GRACE_SECONDS", 0.0)
    assert store.scan_project_networks(project, live=False).orphans == [
        "networks/up.record"
    ]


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
    from pypsa_app.backend.kernel import record as kernel_record

    _app, _project, root = env
    source = write_nc(tiny(), root / "study.nc")

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(kernel_record, "write_network_record", full)

    with pytest.raises(kernel_record.TransientRecordError):
        convert_to_record(
            source,
            root / "study.record",
            staging_root=root / ".pypsa-app" / "staging",
            origin="converted",
            source_path="study.nc",
            run_id=None,
            display_name="study.nc",
            replace=True,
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
        )


def test_a_record_is_current_right_after_an_upload_publishes(env) -> None:
    _app, project, root = env
    _upload_record(project, root)

    listed = store.scan_project_networks(project, live=False)

    assert listed.to_queue == []
    assert [e.state for e in listed.entries] == ["ready"]


def test_export_response_leaves_no_temp_file_when_the_write_fails(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, project, _root = env
    add_record_network(project, "results/grid.record", sited_network())
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def boom(self: pypsa.Network, *_args: object, **_kwargs: object) -> None:
        msg = "disk full"
        raise RuntimeError(msg)

    monkeypatch.setattr(pypsa.Network, "export_to_netcdf", boom)

    with pytest.raises(RuntimeError, match="disk full"):
        export.export_response(project, "results/grid.record")

    assert not list(scratch.iterdir())


def test_export_response_leaves_no_temp_file_when_the_response_fails(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app, project, _root = env
    add_record_network(project, "results/grid.record", sited_network())
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def boom(*_args: object, **_kwargs: object) -> None:
        msg = "no response"
        raise RuntimeError(msg)

    monkeypatch.setattr(export, "FileResponse", boom)

    with pytest.raises(RuntimeError, match="no response"):
        export.export_response(project, "results/grid.record")

    assert not list(scratch.iterdir())


def test_workdir_listing_of_the_root_reports_the_empty_path(env) -> None:
    _app, project, root = env
    (root / "results").mkdir()

    listed = workdir_listing(project, "")

    assert listed.path == ""
    assert [entry.path for entry in listed.entries] == ["results"]
