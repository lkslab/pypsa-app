"""The store API over moto: pointers, the object redirect, uploads."""

import hashlib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import boto3
import pytest
import requests
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from moto import mock_aws
from sqlalchemy import event, false
from sqlalchemy.orm import ORMExecuteState, Session

from pypsa_app.backend.api.routes.store import router as store_router
from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.models import Project, Run, RunStatus, StorePointer
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store import access
from tests.support.settings import settings_override

NAME = "store"
MIB = 1024 * 1024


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


def _run(db: Session, status: RunStatus = RunStatus.RUNNING, **kw: object) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(project)
    db.commit()
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="wf", status=status, **kw
    )
    db.add(run)
    db.commit()
    return run


@pytest.fixture
def run(db: Session) -> Run:
    return _run(db)


@pytest.fixture
def auth(db: Session, run: Run) -> dict[str, str]:
    token = mint_run_token(db, run.id)
    db.commit()
    return {"Authorization": f"Bearer {token}"}


def _put_blob(bkt: Bucket, data: bytes) -> tuple[str, int]:
    digest = hashlib.sha256(data).hexdigest()
    boto3.client("s3", region_name="us-east-1").put_object(
        Bucket=NAME, Key=f"objects/{digest}", Body=data
    )
    return digest, len(data)


def _file(digest: str, size: int, path: str = "") -> dict[str, object]:
    return {"path": path, "hash": digest, "size": size}


def test_lookup_404(client: TestClient) -> None:
    assert client.get("/store/pointers/missing.nc").status_code == 404


def test_file_pointer_round_trip(
    client: TestClient, bkt: Bucket, auth: dict[str, str], run: Run
) -> None:
    digest, size = _put_blob(bkt, b"hello")

    put = client.put(
        "/store/pointers/k.nc", json={"files": [_file(digest, size)]}, headers=auth
    )
    got = client.get("/store/pointers/k.nc")

    assert put.status_code == 200
    assert put.json() == {"written": True}
    body = got.json()
    assert body["files"] == [_file(digest, size)]
    assert body["created_at"]


def test_tree_pointer_round_trip(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"bb")
    files = [_file(a, sa, "x/a.txt"), _file(b, sb, "b.txt")]

    assert (
        client.put(
            "/store/pointers/tree", json={"files": files}, headers=auth
        ).status_code
        == 200
    )
    got = client.get("/store/pointers/tree").json()

    assert sorted(got["files"], key=lambda f: f["path"]) == sorted(
        files, key=lambda f: f["path"]
    )


def test_write_records_the_producer_run(
    client: TestClient, bkt: Bucket, auth: dict[str, str], run: Run, db: Session
) -> None:
    from pypsa_app.backend.models import StoreTier

    digest, size = _put_blob(bkt, b"p")
    client.put(
        "/store/pointers/p.nc", json={"files": [_file(digest, size)]}, headers=auth
    )

    db.expire_all()
    row = db.query(StorePointer).one()
    assert row.producer_run_id == run.id
    assert row.tier == StoreTier.PUBLIC


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer nope"},
    ],
    ids=["missing", "non-bearer", "empty-bearer", "unknown"],
)
def test_write_needs_a_valid_bearer(
    client: TestClient, bkt: Bucket, headers: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"h")
    r = client.put(
        "/store/pointers/k.nc", json={"files": [_file(digest, size)]}, headers=headers
    )
    assert r.status_code == 401


def test_write_with_an_expired_token_is_401(
    client: TestClient, bkt: Bucket, db: Session
) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        run_token_grace=0,
    )
    done = _run(db, RunStatus.COMPLETED, completed_at=utcnow() - timedelta(hours=1))
    token = mint_run_token(db, done.id)
    db.commit()
    digest, size = _put_blob(bkt, b"e")

    r = client.put(
        "/store/pointers/k.nc",
        json={"files": [_file(digest, size)]},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 401


def test_write_naming_an_absent_blob_is_422(
    client: TestClient, auth: dict[str, str]
) -> None:
    r = client.put(
        "/store/pointers/k.nc", json={"files": [_file("a" * 64, 3)]}, headers=auth
    )
    assert r.status_code == 422


def test_write_with_a_different_size_is_422(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"abc")
    r = client.put(
        "/store/pointers/k.nc", json={"files": [_file(digest, size + 1)]}, headers=auth
    )
    assert r.status_code == 422


@pytest.mark.parametrize("name", ["..", "."])
def test_dot_names_are_refused(
    client: TestClient, bkt: Bucket, auth: dict[str, str], name: str
) -> None:
    digest, size = _put_blob(bkt, b"d")
    r = client.put(
        f"/store/pointers/{name}", json={"files": [_file(digest, size)]}, headers=auth
    )
    assert r.status_code in (404, 422)


@pytest.mark.parametrize("path", ["../x", "/abs", "a//b", "a/../b"])
def test_tree_paths_must_be_relative(
    client: TestClient, bkt: Bucket, auth: dict[str, str], path: str
) -> None:
    digest, size = _put_blob(bkt, b"d")
    r = client.put(
        "/store/pointers/t",
        json={"files": [_file(digest, size, path)]},
        headers=auth,
    )
    assert r.status_code == 422


def test_conflicting_rewrite_is_409_and_identical_is_not_written(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"b")
    url = "/store/pointers/k.nc"
    assert client.put(url, json={"files": [_file(a, sa)]}, headers=auth).json() == {
        "written": True
    }

    same = client.put(url, json={"files": [_file(a, sa)]}, headers=auth)
    other = client.put(url, json={"files": [_file(b, sb)]}, headers=auth)

    assert same.status_code == 200
    assert same.json() == {"written": False}
    assert other.status_code == 409
    assert client.get(url).json()["files"] == [_file(a, sa)]


def test_object_redirects_for_a_named_hash_without_a_credential(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"payload")
    client.put(
        "/store/pointers/k.nc", json={"files": [_file(digest, size)]}, headers=auth
    )

    r = client.get(f"/store/objects/{digest}")

    assert r.status_code == 307
    assert f"objects/{digest}" in r.headers["location"]
    assert "Signature" in r.headers["location"]


def test_object_is_404_for_an_unnamed_hash(client: TestClient, bkt: Bucket) -> None:
    digest, _ = _put_blob(bkt, b"orphan")
    assert client.get(f"/store/objects/{digest}").status_code == 404


def test_upload_present(client: TestClient, bkt: Bucket, auth: dict[str, str]) -> None:
    digest, size = _put_blob(bkt, b"here")
    r = client.post("/store/uploads", json={"hash": digest, "size": size}, headers=auth)
    assert r.status_code == 200
    assert r.json() == {"state": "present"}


def test_upload_needs_a_token(client: TestClient) -> None:
    r = client.post("/store/uploads", json={"hash": "a" * 64, "size": 1})
    assert r.status_code == 401


def test_upload_single(client: TestClient, auth: dict[str, str]) -> None:
    r = client.post("/store/uploads", json={"hash": "b" * 64, "size": 10}, headers=auth)
    body = r.json()
    assert body["state"] == "single"
    assert "objects/" + "b" * 64 in body["url"]


def test_upload_multipart_caps_the_part_count(
    client: TestClient, auth: dict[str, str]
) -> None:
    size = 1024 * 1024 * MIB  # 1 TiB, over 10000 default parts
    r = client.post(
        "/store/uploads", json={"hash": "c" * 64, "size": size}, headers=auth
    )
    body = r.json()
    assert body["state"] == "multipart"
    assert body["upload_id"]
    assert len(body["urls"]) == 10000
    assert body["part_size"] * 10000 >= size


def test_multipart_completion_assembles_the_object(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        store_part_size=5 * MIB,
    )
    data = b"x" * (5 * MIB) + b"y" * 1024
    digest = hashlib.sha256(data).hexdigest()
    start = client.post(
        "/store/uploads", json={"hash": digest, "size": len(data)}, headers=auth
    ).json()
    assert start["state"] == "multipart"
    assert start["part_size"] == 5 * MIB
    assert len(start["urls"]) == 2
    parts = []
    for n, (url, chunk) in enumerate(
        zip(start["urls"], [data[: 5 * MIB], data[5 * MIB :]], strict=True), 1
    ):
        resp = requests.put(url, data=chunk, timeout=30)
        parts.append({"number": n, "etag": resp.headers["etag"]})

    r = client.post(
        "/store/uploads/complete",
        json={
            "hash": digest,
            "size": len(data),
            "upload_id": start["upload_id"],
            "parts": parts,
        },
        headers=auth,
    )

    assert r.status_code == 200
    assert r.json() == {"state": "present"}
    assert bkt.head(digest) == len(data)


def test_size_mismatched_completion_is_422_and_deletes(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"short")

    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size + 5, "upload_id": None, "parts": []},
        headers=auth,
    )

    assert r.status_code == 422
    assert bkt.head(digest) is None


def test_single_completion_succeeds_on_matching_size(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"ok")
    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size, "upload_id": None, "parts": []},
        headers=auth,
    )
    assert r.status_code == 200
    assert r.json() == {"state": "present"}


def _publish(client: TestClient, auth: dict[str, str], digest: str, size: int) -> None:
    r = client.put(
        "/store/pointers/pub.nc", json={"files": [_file(digest, size)]}, headers=auth
    )
    assert r.status_code == 200


def test_upload_of_a_published_hash_at_another_size_is_422(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"published")
    _publish(client, auth, digest, size)

    wrong = client.post(
        "/store/uploads", json={"hash": digest, "size": size + 1}, headers=auth
    )
    right = client.post(
        "/store/uploads", json={"hash": digest, "size": size}, headers=auth
    )

    assert wrong.status_code == 422
    assert right.json() == {"state": "present"}


def test_completion_never_deletes_a_published_object(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"published")
    _publish(client, auth, digest, size)

    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size + 5, "upload_id": None, "parts": []},
        headers=auth,
    )

    assert r.status_code == 422
    assert bkt.head(digest) == size


def test_tree_path_dot_is_refused(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"d")
    r = client.put(
        "/store/pointers/t",
        json={"files": [_file(digest, size, "."), _file(digest, size, "a")]},
        headers=auth,
    )
    assert r.status_code == 422


def test_wrong_part_etag_is_422(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    upload_id = bkt.start_multipart("d" * 64)
    r = client.post(
        "/store/uploads/complete",
        json={
            "hash": "d" * 64,
            "size": 10,
            "upload_id": upload_id,
            "parts": [{"number": 1, "etag": "x"}],
        },
        headers=auth,
    )
    assert r.status_code == 422


@contextmanager
def _stale_name_check() -> Iterator[None]:
    """Make the next pointer read come back empty, as in a concurrent race."""
    fired: list[bool] = []

    def empty(state: ORMExecuteState) -> object:
        if fired or not state.is_select or "store_pointers" not in str(state.statement):
            return None
        fired.append(True)
        return state.invoke_statement(statement=state.statement.where(false()))

    event.listen(Session, "do_orm_execute", empty)
    try:
        yield
    finally:
        event.remove(Session, "do_orm_execute", empty)


@pytest.mark.parametrize("first", ["file", "tree"])
def test_racing_file_and_tree_writers_of_one_name_second_gets_409(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    first: str,
) -> None:
    digest, size = _put_blob(bkt, b"d")
    file_body = {"files": [_file(digest, size)]}
    tree_body = {"files": [_file(digest, size, "a")]}
    bodies = {"file": file_body, "tree": tree_body}
    second = "tree" if first == "file" else "file"
    assert (
        client.put("/store/pointers/x", json=bodies[first], headers=auth).status_code
        == 200
    )

    with _stale_name_check():
        r = client.put("/store/pointers/x", json=bodies[second], headers=auth)

    assert r.status_code == 409
    assert client.get("/store/pointers/x").json()["files"] == bodies[first]["files"]


def test_racing_identical_rewrite_is_not_written(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
) -> None:
    digest, size = _put_blob(bkt, b"d")
    body = {"files": [_file(digest, size, "a")]}
    client.put("/store/pointers/x", json=body, headers=auth)

    with _stale_name_check():
        r = client.put("/store/pointers/x", json=body, headers=auth)

    assert r.status_code == 200
    assert r.json() == {"written": False}


def test_multipart_completion_of_a_published_hash_assembles_nothing(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"published")
    upload_id = bkt.start_multipart(digest)
    _publish(client, auth, digest, size)

    r = client.post(
        "/store/uploads/complete",
        json={
            "hash": digest,
            "size": size,
            "upload_id": upload_id,
            "parts": [{"number": 1, "etag": "x"}],
        },
        headers=auth,
    )

    assert r.status_code == 200
    assert bkt.head(digest) == size
