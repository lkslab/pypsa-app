"""Snapshot publish and read over moto, under a run token and a session."""

import hashlib
import json
import uuid
from collections.abc import Iterator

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
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store import access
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


def _token(db: Session, project: Project) -> dict[str, str]:
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="wf", status=RunStatus.RUNNING
    )
    db.add(run)
    db.commit()
    token = mint_run_token(db, run.id)
    db.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def auth(db: Session, project: Project) -> dict[str, str]:
    return _token(db, project)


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
    auth: dict[str, str],
) -> None:
    files = [_entry("a.txt", b"a"), _entry("d/b.txt", b"bb")]

    res = client.post(_url(project), json=_body(1, files), headers=auth)

    assert res.status_code == 200
    assert res.json() == {"version": 1, "written": True}
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == 1
    header = db.scalar(select(StoreSnapshot))
    assert (header.version, header.cause.value) == (1, "upload")
    raw = bkt.get_bytes(f"projects/{project.id}/snapshots/0000000001.json")
    assert raw is not None
    doc = json.loads(raw)
    assert doc["version"] == 1
    assert [f["path"] for f in doc["files"]] == ["a.txt", "d/b.txt"]
    current = client.get(_url(project, "/current"), headers=auth).json()
    assert current["version"] == 1
    assert sorted(f["path"] for f in current["files"]) == ["a.txt", "d/b.txt"]


def test_second_writer_of_the_same_version_gets_409(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    first = client.post(_url(project), json=_body(1, [_entry("a", b"a")]), headers=auth)
    second = client.post(
        _url(project), json=_body(1, [_entry("b", b"b")]), headers=auth
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["code"] == "snapshot_conflict"


def test_a_version_ahead_of_current_is_409(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    res = client.post(_url(project), json=_body(3, [_entry("a", b"a")]), headers=auth)

    assert res.status_code == 409


def test_identical_republish_is_not_written(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    body = _body(1, [_entry("a", b"a")])
    client.post(_url(project), json=body, headers=auth)

    same_version = client.post(_url(project), json=body, headers=auth)
    next_version = client.post(_url(project), json={**body, "version": 2}, headers=auth)

    assert same_version.json() == {"version": 1, "written": False}
    assert next_version.json() == {"version": 1, "written": False}
    assert client.get(_url(project, "/2"), headers=auth).status_code == 404


def test_a_missing_blob_is_422_naming_the_path(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    ghost = {"path": "gone.txt", "hash": "b" * 64, "size": 3, "mtime_ns": 1, "mode": 1}

    res = client.post(_url(project), json=_body(1, [ghost]), headers=auth)

    assert res.status_code == 422
    assert "gone.txt" in res.text


@pytest.mark.parametrize(
    "path", ["/abs", "../up", "a/../b", ".git/config", ".pixi/x", ".snakemake/conda/e"]
)
def test_bad_or_excluded_paths_are_422(
    client: TestClient, project: Project, auth: dict[str, str], path: str
) -> None:
    res = client.post(_url(project), json=_body(1, [_entry(path, b"a")]), headers=auth)

    assert res.status_code == 422


def test_a_run_token_for_another_project_is_403(
    client: TestClient, db: Session, project: Project
) -> None:
    other = Project(name="other", workflow_sha="sha1")
    db.add(other)
    db.commit()

    res = client.post(
        _url(project), json=_body(1, [_entry("a", b"a")]), headers=_token(db, other)
    )

    assert res.status_code == 403


def test_a_viewer_reads_but_cannot_publish(
    client: TestClient,
    app: FastAPI,
    db: Session,
    project: Project,
    auth: dict[str, str],
) -> None:
    client.post(_url(project), json=_body(1, [_entry("a", b"a")]), headers=auth)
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

    assert res.json() == {"version": 1, "written": True}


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
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    client.post(_url(project), json=_body(1, [entry]), headers=auth)

    res = client.get(f"/store/objects/{entry['hash']}")

    assert res.status_code == 307


def test_a_snapshot_bundle_is_downloadable_through_objects(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    bundle, _size = _put_blob(b"git bundle bytes")
    posted = client.post(
        _url(project), json=_body(1, [entry], bundle_hash=bundle), headers=auth
    )
    assert posted.status_code == 200

    res = client.get(f"/store/objects/{bundle}")

    assert res.status_code == 307


def test_a_missing_bundle_is_422_naming_the_bundle(
    client: TestClient, project: Project, auth: dict[str, str]
) -> None:
    entry = _entry("a", b"payload")
    ghost = "c" * 64

    res = client.post(
        _url(project), json=_body(1, [entry], bundle_hash=ghost), headers=auth
    )

    assert res.status_code == 422
    assert ghost in res.text


def test_an_unreachable_bucket_during_blob_checks_is_503(
    client: TestClient,
    project: Project,
    auth: dict[str, str],
    bkt: Bucket,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _entry("a", b"payload")

    def down(_digest: str) -> int | None:
        raise BucketUnavailableError

    monkeypatch.setattr(bkt, "head_blob", down)

    res = client.post(_url(project), json=_body(1, [entry]), headers=auth)

    assert res.status_code == 503
