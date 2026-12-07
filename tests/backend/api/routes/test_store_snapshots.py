"""Snapshot publish and read over moto, under a run token and a session."""

import hashlib
import json
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta

import boto3
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from moto import mock_aws
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.store import router as store_router
from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Run,
    RunStatus,
    StoreSnapshot,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.store import SnapshotPublish
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store import access
from pypsa_app.backend.services.store.snapshots import commit_proposal
from tests.support.users import add_member, add_user, authenticate_as

NAME = "store"


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((store_router, "/store"),)


@pytest.fixture
def db(engine_db: Session) -> Session:
    return engine_db


@pytest.fixture
def bkt(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=NAME)
        b = Bucket(
            endpoint=None,
            name=NAME,
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )
        monkeypatch.setattr(access, "bucket", lambda: b)
        yield b


@pytest.fixture
def client(app: FastAPI, bkt: Bucket) -> TestClient:
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def project(db: Session) -> Project:
    p = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(p)
    db.commit()
    return p


def _token(
    db: Session,
    project: Project,
    *,
    status: RunStatus = RunStatus.RUNNING,
    published: bool | None = None,
    created_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> tuple[dict[str, str], uuid.UUID]:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=status,
        published=published,
        created_at=created_at or utcnow(),
        completed_at=completed_at,
    )
    db.add(run)
    db.commit()
    token = mint_run_token(db, run.id)
    db.commit()
    return {"Authorization": f"Bearer {token}"}, run.id


@pytest.fixture
def auth(db: Session, project: Project) -> dict[str, str]:
    return _token(db, project)[0]


@pytest.fixture
def editor(app: FastAPI, db: Session, project: Project) -> dict[str, str]:
    """An editor session: a request without a bearer header resolves to it."""
    user = add_user(db)
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    return {}


def _put_blob(data: bytes) -> tuple[str, int]:
    digest = hashlib.sha256(data).hexdigest()
    boto3.client("s3", region_name="us-east-1").put_object(
        Bucket=NAME, Key=f"objects/{digest}", Body=data
    )
    return digest, len(data)


def _entry(path: str, data: bytes) -> dict[str, object]:
    digest, size = _put_blob(data)
    return {"path": path, "hash": digest, "size": size, "mtime_ns": 5, "mode": 420}


def _body(version: int, files: list[dict[str, object]], **kw: object) -> dict:
    return {
        "version": version,
        "bundle_hash": None,
        "refs_digest": "a" * 64,
        "origin_url": None,
        "pinned_ref": None,
        "run_id": None,
        "message_id": None,
        "cause": "upload",
        "files": files,
        **kw,
    }


def _url(project: Project, tail: str = "") -> str:
    return f"/store/projects/{project.id}/snapshots{tail}"


def test_first_publish_creates_version_one_rows_and_index(
    client: TestClient,
    bkt: Bucket,
    db: Session,
    project: Project,
    editor: dict[str, str],
) -> None:
    files = [_entry("a.txt", b"a"), _entry("d/b.txt", b"bb")]

    res = client.post(_url(project), json=_body(1, files), headers=editor)

    assert res.status_code == 200
    assert res.json() == {"version": 1, "written": True, "merged": False}
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == 1
    header = db.scalar(select(StoreSnapshot))
    assert (header.version, header.cause.value) == (1, "upload")
    raw = bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json")
    assert raw is not None
    doc = json.loads(raw)
    assert doc["version"] == 1
    assert [f["path"] for f in doc["files"]] == ["a.txt", "d/b.txt"]
    current = client.get(_url(project, "/current"), headers=editor).json()
    assert current["version"] == 1
    assert sorted(f["path"] for f in current["files"]) == ["a.txt", "d/b.txt"]


def test_second_writer_of_the_same_version_gets_409(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    first = client.post(
        _url(project), json=_body(1, [_entry("a", b"a")]), headers=editor
    )
    second = client.post(
        _url(project), json=_body(1, [_entry("b", b"b")]), headers=editor
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["code"] == "snapshot_conflict"


def test_a_version_ahead_of_current_is_409(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    res = client.post(_url(project), json=_body(3, [_entry("a", b"a")]), headers=editor)

    assert res.status_code == 409


def test_identical_republish_is_not_written(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    body = _body(1, [_entry("a", b"a")])
    client.post(_url(project), json=body, headers=editor)

    same_version = client.post(_url(project), json=body, headers=editor)
    next_version = client.post(
        _url(project), json={**body, "version": 2}, headers=editor
    )

    assert same_version.json() == {"version": 1, "written": False, "merged": False}
    assert next_version.json() == {"version": 1, "written": False, "merged": False}
    assert client.get(_url(project, "/2"), headers=editor).status_code == 404


def test_a_missing_blob_is_422_naming_the_path(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    ghost = {"path": "gone.txt", "hash": "b" * 64, "size": 3, "mtime_ns": 1, "mode": 1}

    res = client.post(_url(project), json=_body(1, [ghost]), headers=editor)

    assert res.status_code == 422
    assert "gone.txt" in res.text


@pytest.mark.parametrize(
    "path", ["/abs", "../up", "a/../b", ".git/config", ".pixi/x", ".snakemake/conda/e"]
)
def test_bad_or_excluded_paths_are_422(
    client: TestClient, project: Project, editor: dict[str, str], path: str
) -> None:
    res = client.post(
        _url(project), json=_body(1, [_entry(path, b"a")]), headers=editor
    )

    assert res.status_code == 422


def test_a_run_token_for_another_project_is_403(
    client: TestClient, db: Session, project: Project
) -> None:
    other = Project(name="other", workflow_sha="sha1")
    db.add(other)
    db.commit()

    res = client.post(
        _url(project), json=_body(1, [_entry("a", b"a")]), headers=_token(db, other)[0]
    )

    assert res.status_code == 403


@pytest.mark.parametrize("state", ["running", "grace"])
def test_a_run_token_cannot_direct_publish(
    client: TestClient, db: Session, project: Project, state: str
) -> None:
    now = utcnow()
    if state == "grace":
        auth, _ = _token(
            db,
            project,
            status=RunStatus.COMPLETED,
            published=True,
            created_at=now - timedelta(minutes=5),
            completed_at=now - timedelta(seconds=60),
        )
    else:
        auth, _ = _token(db, project)

    res = client.post(
        _url(project), json=_body(1, [_entry("a", b"a")], cause="upload"), headers=auth
    )

    assert res.status_code == 403
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version is None


def test_a_viewer_reads_but_cannot_publish(
    client: TestClient,
    app: FastAPI,
    db: Session,
    project: Project,
    editor: dict[str, str],
) -> None:
    client.post(_url(project), json=_body(1, [_entry("a", b"a")]), headers=editor)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    read = client.get(_url(project, "/1"))
    write = client.post(_url(project), json=_body(2, [_entry("b", b"b")]))

    assert read.status_code == 200
    assert write.status_code == 403


def test_an_editor_session_publishes(
    client: TestClient, app: FastAPI, db: Session, project: Project
) -> None:
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = client.post(_url(project), json=_body(1, [_entry("a", b"a")]))

    assert res.json() == {"version": 1, "written": True, "merged": False}


def test_an_editor_session_uploads_with_a_body_project(
    client: TestClient, app: FastAPI, db: Session, project: Project
) -> None:
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    digest = hashlib.sha256(b"x").hexdigest()

    ok = client.post(
        "/store/uploads",
        json={"hash": digest, "size": 1, "project_id": str(project.id)},
    )
    bare = client.post("/store/uploads", json={"hash": digest, "size": 1})

    assert ok.json()["state"] == "single"
    assert bare.status_code == 422


def test_a_snapshot_blob_is_downloadable_through_objects(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    client.post(_url(project), json=_body(1, [entry]), headers=editor)

    res = client.get(f"/store/objects/{entry['hash']}")

    assert res.status_code == 307


def test_a_snapshot_bundle_is_downloadable_through_objects(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    bundle, _size = _put_blob(b"git bundle bytes")
    posted = client.post(
        _url(project), json=_body(1, [entry], bundle_hash=bundle), headers=editor
    )
    assert posted.status_code == 200

    res = client.get(f"/store/objects/{bundle}")

    assert res.status_code == 307


def test_a_missing_bundle_is_422_naming_the_bundle(
    client: TestClient, project: Project, editor: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    ghost = "c" * 64

    res = client.post(
        _url(project), json=_body(1, [entry], bundle_hash=ghost), headers=editor
    )

    assert res.status_code == 422
    assert ghost in res.text


def test_an_unreachable_bucket_during_blob_checks_is_503(
    client: TestClient,
    project: Project,
    editor: dict[str, str],
    bkt: Bucket,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _entry("a", b"payload")

    def down(_digest: str) -> int | None:
        raise BucketUnavailableError

    monkeypatch.setattr(bkt, "head_blob", down)

    res = client.post(_url(project), json=_body(1, [entry]), headers=editor)

    assert res.status_code == 503


def _run_auth(db: Session, project: Project) -> tuple[dict[str, str], uuid.UUID]:
    return _token(db, project, published=False)


def _proposal(
    base: int, run_id: uuid.UUID | None, files: list[dict[str, object]], **kw: object
) -> dict:
    body = _body(0, files, run_id=None if run_id is None else str(run_id), **kw)
    del body["version"]
    return {**body, "base_version": base, "cause": "run"}


def _seed(
    client: TestClient, project: Project, auth: dict[str, str], files: list
) -> None:
    res = client.post(_url(project), json=_body(1, files), headers=auth)
    assert res.json()["written"] is True


def _paths(
    client: TestClient, project: Project, auth: dict[str, str]
) -> dict[str, str]:
    cur = client.get(_url(project, "/current"), headers=auth).json()
    return {f["path"]: f["hash"] for f in cur["files"]}


def test_a_proposal_on_current_commits_the_rows_as_sent(
    client: TestClient, bkt: Bucket, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    files = [_entry("a", b"a")]

    res = client.post(_url(project), json=_proposal(0, run_id, files), headers=auth)

    assert res.json() == {"version": 1, "written": True, "merged": False}
    assert _paths(client, project, auth) == {"a": files[0]["hash"]}
    db.expire_all()
    header = db.scalar(select(StoreSnapshot))
    assert (header.base_version, header.run_id) == (0, run_id)
    doc = json.loads(bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json"))
    assert (doc["base_version"], doc["run_id"]) == (0, str(run_id))
    assert db.get(Run, run_id).published is True


def test_a_changed_path_wins_and_an_untouched_path_takes_current(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    hub_b = _entry("b", b"hub-b")
    client.post(_url(project), json=_body(2, [a, hub_b]), headers=editor)
    new_a = _entry("a", b"run-a")

    res = client.post(
        _url(project), json=_proposal(1, run_id, [new_a, b]), headers=auth
    )

    assert res.json() == {"version": 3, "written": True, "merged": True}
    assert _paths(client, project, auth) == {"a": new_a["hash"], "b": hub_b["hash"]}
    db.expire_all()
    assert (
        db.scalar(select(StoreSnapshot).where(StoreSnapshot.version == 3)).base_version
        == 1
    )


def test_an_added_path_wins(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    client.post(_url(project), json=_body(2, [a, _entry("h", b"h")]), headers=editor)
    new = _entry("n", b"n")

    client.post(_url(project), json=_proposal(1, run_id, [a, new]), headers=auth)

    assert set(_paths(client, project, auth)) == {"a", "h", "n"}


def test_a_deletion_holds_when_the_hub_left_the_path_and_yields_otherwise(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    hub_b = _entry("b", b"hub-b")
    client.post(_url(project), json=_body(2, [a, hub_b]), headers=editor)

    client.post(_url(project), json=_proposal(1, run_id, []), headers=auth)

    assert _paths(client, project, auth) == {"b": hub_b["hash"]}


def test_a_deletion_of_an_untouched_path_is_dropped(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a, b = _entry("a", b"a"), _entry("b", b"b")
    _seed(client, project, editor, [a, b])
    hub_c = _entry("c", b"c")
    client.post(_url(project), json=_body(2, [a, b, hub_c]), headers=editor)

    client.post(_url(project), json=_proposal(1, run_id, [a]), headers=auth)

    assert set(_paths(client, project, auth)) == {"a", "c"}


def test_a_proposal_with_a_missing_blob_is_422(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    ghost = {"path": "g", "hash": "c" * 64, "size": 3, "mtime_ns": 1, "mode": 420}

    res = client.post(_url(project), json=_proposal(0, run_id, [ghost]), headers=auth)

    assert res.status_code == 422


def test_a_replay_answers_not_written(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)
    body = _proposal(0, run_id, [_entry("a", b"a")])
    client.post(_url(project), json=body, headers=auth)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json() == {"version": 1, "written": False, "merged": False}


def test_a_noop_proposal_flips_published_without_a_version(
    client: TestClient, db: Session, project: Project, editor: dict[str, str]
) -> None:
    auth, run_id = _run_auth(db, project)
    a = _entry("a", b"a")
    _seed(client, project, editor, [a])
    seeded = db.scalar(select(StoreSnapshot))
    body = _proposal(1, run_id, [a], refs_digest=seeded.refs_digest)

    res = client.post(_url(project), json=body, headers=auth)

    assert res.json()["written"] is False
    assert res.json()["version"] == 1
    db.expire_all()
    assert db.get(Run, run_id).published is True
    assert client.get(_url(project, "/2"), headers=auth).status_code == 404


def test_a_base_ahead_of_current_is_422(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _run_auth(db, project)

    res = client.post(_url(project), json=_proposal(4, run_id, []), headers=auth)

    assert res.status_code == 422


def test_a_token_of_another_run_is_403(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, _ = _run_auth(db, project)

    res = client.post(_url(project), json=_proposal(0, uuid.uuid4(), []), headers=auth)

    assert res.status_code == 403


def test_both_version_and_base_version_is_422(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    res = client.post(
        _url(project), json={**_body(1, []), "base_version": 0}, headers=auth
    )

    assert res.status_code == 422


def test_a_proposal_does_not_flag_a_run_of_another_project(
    db: Session, bkt: Bucket, project: Project
) -> None:
    other = Project(name=f"o-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(other)
    db.commit()
    foreign = Run(
        id=uuid.uuid4(), project_id=other.id, workflow="wf", status=RunStatus.RUNNING
    )
    foreign.published = False
    db.add(foreign)
    db.commit()
    body = SnapshotPublish.model_validate(_proposal(0, foreign.id, [_entry("a", b"a")]))

    commit_proposal(db, bkt, project.id, body, caller_run_id=None)

    db.expire_all()
    assert db.get(Run, foreign.id).published is False


REFUSED = "the run token's run is neither live nor pending publish"


def test_a_running_run_proposes(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _token(
        db, project, status=RunStatus.RUNNING, published=None, created_at=utcnow()
    )

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 200
    assert res.json()["written"] is True


def test_a_terminal_run_pending_publish_proposes(
    client: TestClient, db: Session, project: Project
) -> None:
    now = utcnow()
    auth, run_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=False,
        created_at=now - timedelta(minutes=5),
        completed_at=now - timedelta(seconds=60),
    )

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 200
    assert res.json()["written"] is True


def test_an_older_pending_run_lands_after_a_newer_one(
    client: TestClient, db: Session, project: Project
) -> None:
    t0 = utcnow() - timedelta(minutes=10)
    done = utcnow() - timedelta(seconds=60)
    old_auth, old_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=False,
        created_at=t0,
        completed_at=done,
    )
    new_auth, new_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=False,
        created_at=t0 + timedelta(minutes=1),
        completed_at=done,
    )
    first = client.post(
        _url(project), json=_proposal(0, new_id, [_entry("n", b"n")]), headers=new_auth
    )
    assert first.json()["version"] == 1

    res = client.post(
        _url(project), json=_proposal(0, old_id, [_entry("o", b"o")]), headers=old_auth
    )

    assert res.status_code == 200
    assert res.json() == {"version": 2, "written": True, "merged": True}


def test_a_published_run_inside_its_grace_is_403(
    client: TestClient, db: Session, project: Project
) -> None:
    now = utcnow()
    auth, run_id = _token(
        db,
        project,
        status=RunStatus.COMPLETED,
        published=True,
        created_at=now - timedelta(minutes=5),
        completed_at=now - timedelta(seconds=60),
    )

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 403
    assert REFUSED in res.json()["detail"]


def test_a_run_with_nothing_to_publish_inside_its_grace_is_403(
    client: TestClient, db: Session, project: Project
) -> None:
    now = utcnow()
    auth, run_id = _token(
        db,
        project,
        status=RunStatus.FAILED,
        published=None,
        created_at=now - timedelta(minutes=5),
        completed_at=now - timedelta(seconds=60),
    )

    res = client.post(
        _url(project), json=_proposal(0, run_id, [_entry("a", b"a")]), headers=auth
    )

    assert res.status_code == 403


def test_a_replay_from_a_published_run_answers_not_written(
    client: TestClient, db: Session, project: Project
) -> None:
    auth, run_id = _token(
        db, project, status=RunStatus.RUNNING, published=False, created_at=utcnow()
    )
    body = _proposal(0, run_id, [_entry("a", b"a")])
    assert client.post(_url(project), json=body, headers=auth).json()["written"]
    run = db.get(Run, run_id)
    db.refresh(run)
    run.status = RunStatus.COMPLETED
    run.completed_at = utcnow()
    db.commit()

    res = client.post(_url(project), json=body, headers=auth)

    assert res.status_code == 200
    assert res.json() == {"version": 1, "written": False, "merged": False}
