"""The store API over moto: pointers, the object redirect, uploads."""

import base64
import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
import requests
from botocore.exceptions import ClientError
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
from tests.support.users import anonymous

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


def test_pointer_write_leaves_an_index_object(
    client: TestClient, bkt: Bucket, auth: dict[str, str], run: Run
) -> None:
    a, sa = _put_blob(bkt, b"a")
    b, sb = _put_blob(bkt, b"bb")
    files = [_file(a, sa, "x/a.txt"), _file(b, sb, "b.txt")]

    put = client.put("/store/pointers/tree", json={"files": files}, headers=auth)

    assert put.status_code == 200
    raw = bkt.get_bytes("index/pointers/public/tree.json")
    assert raw is not None
    doc = json.loads(raw)
    assert doc["run_id"] == str(run.id)
    assert doc["created_at"]
    assert sorted(doc["files"], key=lambda f: f["path"]) == sorted(
        files, key=lambda f: f["path"]
    )


def test_identical_rewrite_leaves_the_index_unchanged(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    a, sa = _put_blob(bkt, b"a")
    url = "/store/pointers/k.nc"
    body = {"files": [_file(a, sa)]}
    client.put(url, json=body, headers=auth)
    key = "index/pointers/public/k.nc.json"
    before = boto3.client("s3", region_name="us-east-1").head_object(
        Bucket=NAME, Key=key
    )

    again = client.put(url, json=body, headers=auth)

    after = boto3.client("s3", region_name="us-east-1").head_object(
        Bucket=NAME, Key=key
    )
    assert again.json() == {"written": False}
    assert after["ETag"] == before["ETag"]
    assert after["LastModified"] == before["LastModified"]


def test_bucket_failure_on_the_index_rolls_back_with_503(
    client: TestClient,
    bkt: Bucket,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, sa = _put_blob(bkt, b"a")

    def boom(**_: object) -> None:
        raise ClientError({"Error": {"Code": "500"}}, "PutObject")

    monkeypatch.setattr(bkt._client, "put_object", boom)

    put = client.put(
        "/store/pointers/k.nc", json={"files": [_file(a, sa)]}, headers=auth
    )

    assert put.status_code == 503
    assert client.get("/store/pointers/k.nc").status_code == 404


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


def test_upload_needs_a_token(app: FastAPI, client: TestClient) -> None:
    anonymous(app)
    r = client.post("/store/uploads", json={"hash": "a" * 64, "size": 1})
    assert r.status_code == 401


def test_upload_single(client: TestClient, auth: dict[str, str]) -> None:
    r = client.post("/store/uploads", json={"hash": "b" * 64, "size": 10}, headers=auth)
    body = r.json()
    assert body["state"] == "single"
    assert "objects/" + "b" * 64 in body["url"]


def test_upload_single_signs_the_checksum(
    client: TestClient, auth: dict[str, str]
) -> None:
    r = client.post("/store/uploads", json={"hash": "b" * 64, "size": 10}, headers=auth)
    query = parse_qs(urlsplit(r.json()["url"]).query)
    assert "x-amz-checksum-sha256" in query["X-Amz-SignedHeaders"][0].split(";")


PART = 10


@pytest.fixture
def small_parts(client: TestClient, auth: dict[str, str]) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        store_part_size=PART,
    )


def _put_parts(
    client: TestClient, auth: dict[str, str], data: bytes, *, skip: int | None = None
) -> tuple[str, list[str]]:
    """Negotiate and upload the parts of `data`, leaving out part `skip`."""
    digest = hashlib.sha256(data).hexdigest()
    pieces = [data[i : i + PART] for i in range(0, len(data), PART)]
    hashes = [hashlib.sha256(p).hexdigest() for p in pieces]
    r = client.post(
        "/store/uploads/parts",
        json={"hash": digest, "size": len(data), "parts": hashes},
        headers=auth,
    )
    assert r.status_code == 200
    for i, (url, piece, h) in enumerate(zip(r.json()["urls"], pieces, hashes)):
        if url is None or i == skip:
            continue
        checksum = base64.b64encode(bytes.fromhex(h)).decode()
        put = requests.put(
            url, data=piece, headers={"x-amz-checksum-sha256": checksum}, timeout=30
        )
        assert put.status_code == 200
    return digest, hashes


def _complete(
    client: TestClient, auth: dict[str, str], digest: str, size: int, parts: list[str]
) -> requests.Response:
    return client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size, "parts": parts},
        headers=auth,
    )


@pytest.mark.usefixtures("small_parts")
def test_upload_over_the_part_size_negotiates_chunked(
    client: TestClient, auth: dict[str, str]
) -> None:
    r = client.post("/store/uploads", json={"hash": "c" * 64, "size": 11}, headers=auth)
    assert r.status_code == 200
    assert r.json() == {"state": "chunked", "part_size": PART}


@pytest.mark.usefixtures("small_parts")
def test_wrong_part_count_is_422(client: TestClient, auth: dict[str, str]) -> None:
    r = client.post(
        "/store/uploads/parts",
        json={"hash": "c" * 64, "size": 25, "parts": ["a" * 64, "b" * 64]},
        headers=auth,
    )
    assert r.status_code == 422


@pytest.mark.usefixtures("small_parts")
@pytest.mark.parametrize(
    "path", ["/store/uploads", "/store/uploads/parts", "/store/uploads/complete"]
)
def test_a_run_token_uploads_only_for_its_own_project(
    client: TestClient, db: Session, run: Run, auth: dict[str, str], path: str
) -> None:
    # The wrong part count fails in the service, so a 403 shows the gate ran first.
    body = {"hash": "c" * 64, "size": 25, "parts": ["a" * 64, "b" * 64]}
    foreign = str(_run(db).project_id)
    r = client.post(path, json={**body, "project_id": foreign}, headers=auth)
    assert r.status_code == 403
    assert r.json()["detail"] == "the run token belongs to another project"
    own = {**body, "project_id": str(run.project_id)}
    assert client.post(path, json=own, headers=auth).status_code != 403
    assert client.post(path, json=body, headers=auth).status_code != 403


@pytest.mark.usefixtures("small_parts")
def test_completion_with_a_missing_part_is_422(
    client: TestClient, auth: dict[str, str]
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data, skip=1)
    assert _complete(client, auth, digest, len(data), hashes).status_code == 422


@pytest.mark.usefixtures("small_parts")
def test_completion_with_a_short_middle_part_is_422(
    client: TestClient, auth: dict[str, str]
) -> None:
    # The middle part is short, so the sizes sum right but the blob is not chunked.
    pieces = [b"a" * 10, b"b" * 5, b"c" * 10]
    hashes = [hashlib.sha256(p).hexdigest() for p in pieces]
    digest = hashlib.sha256(b"".join(pieces)).hexdigest()
    r = client.post(
        "/store/uploads/parts",
        json={"hash": digest, "size": 25, "parts": hashes},
        headers=auth,
    )
    for url, piece, h in zip(r.json()["urls"], pieces, hashes):
        checksum = base64.b64encode(bytes.fromhex(h)).decode()
        requests.put(
            url, data=piece, headers={"x-amz-checksum-sha256": checksum}, timeout=30
        )
    assert _complete(client, auth, digest, 25, hashes).status_code == 422


@pytest.mark.usefixtures("small_parts")
def test_completion_with_parts_of_other_bytes_is_422(
    client: TestClient, auth: dict[str, str], bkt: Bucket
) -> None:
    claimed = hashlib.sha256(bytes(range(25))).hexdigest()
    _, other = _put_parts(client, auth, bytes(range(1, 26)))

    done = _complete(client, auth, claimed, 25, other)
    again = client.post(
        "/store/uploads", json={"hash": claimed, "size": 25}, headers=auth
    )

    assert done.status_code == 422
    assert bkt.chunk_list(claimed) is None
    assert again.json() == {"state": "chunked", "part_size": PART}


@pytest.mark.usefixtures("small_parts")
def test_completed_chunked_blob_is_present_and_streams(
    client: TestClient, auth: dict[str, str], db: Session, bkt: Bucket
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)

    done = _complete(client, auth, digest, len(data), hashes)
    again = client.post(
        "/store/uploads", json={"hash": digest, "size": len(data)}, headers=auth
    )
    reparts = client.post(
        "/store/uploads/parts",
        json={"hash": digest, "size": len(data), "parts": hashes},
        headers=auth,
    )

    assert done.json() == {"state": "present"}
    assert again.json() == {"state": "present"}
    assert reparts.json() == {"urls": [None, None, None]}
    _publish(client, auth, digest, len(data))
    got = client.get(f"/store/objects/{digest}")
    assert got.status_code == 200
    assert got.content == data
    assert got.headers["content-length"] == str(len(data))


@pytest.mark.usefixtures("small_parts")
def test_completing_over_an_existing_chunked_blob_keeps_its_chunk_list(
    client: TestClient, auth: dict[str, str], bkt: Bucket
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    assert _complete(client, auth, digest, len(data), hashes).status_code == 200
    before = bkt.chunk_list(digest)

    _, other = _put_parts(client, auth, bytes(range(1, 26)))
    done = _complete(client, auth, digest, len(data), other)

    assert done.json() == {"state": "present"}
    assert bkt.chunk_list(digest) == before


@pytest.mark.usefixtures("small_parts")
def test_chunked_blob_with_a_missing_part_is_404(
    client: TestClient, auth: dict[str, str], bkt: Bucket
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    _complete(client, auth, digest, len(data), hashes)
    _publish(client, auth, digest, len(data))
    bkt._client.delete_object(Bucket=NAME, Key=f"objects/{hashes[1]}")

    assert client.get(f"/store/objects/{digest}").status_code == 404


@pytest.mark.usefixtures("small_parts")
def test_completion_from_another_project_keeps_a_published_chunk(
    client: TestClient, auth: dict[str, str], bkt: Bucket, db: Session
) -> None:
    data = bytes(range(25))
    digest, hashes = _put_parts(client, auth, data)
    _complete(client, auth, digest, len(data), hashes)
    _publish(client, auth, digest, len(data))
    other = mint_run_token(db, _run(db).id)
    db.commit()

    r = client.post(
        "/store/uploads/complete",
        json={"hash": hashes[1], "size": 999},
        headers={"Authorization": f"Bearer {other}"},
    )

    assert r.status_code == 422
    assert bkt.head(hashes[1]) == PART
    assert client.get(f"/store/objects/{digest}").status_code != 404


@pytest.mark.usefixtures("small_parts")
def test_parts_for_a_single_part_size_are_422(
    client: TestClient, auth: dict[str, str]
) -> None:
    r = client.post(
        "/store/uploads/parts",
        json={"hash": "c" * 64, "size": PART, "parts": ["a" * 64]},
        headers=auth,
    )
    assert r.status_code == 422


def test_single_put_with_the_checksum_lands_and_completes(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    data = b"x" * 1024
    digest = hashlib.sha256(data).hexdigest()
    start = client.post(
        "/store/uploads", json={"hash": digest, "size": len(data)}, headers=auth
    ).json()
    assert start["state"] == "single"
    checksum = base64.b64encode(bytes.fromhex(digest)).decode()
    resp = requests.put(
        start["url"],
        data=data,
        headers={"x-amz-checksum-sha256": checksum},
        timeout=30,
    )
    assert resp.status_code == 200

    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": len(data)},
        headers=auth,
    )

    assert r.status_code == 200
    assert r.json() == {"state": "present"}
    assert bkt.head(digest) == len(data)


def test_size_mismatched_completion_is_422_and_keeps_the_object(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"short")

    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size + 5},
        headers=auth,
    )

    assert r.status_code == 422
    assert bkt.head(digest) == size


def test_single_completion_succeeds_on_matching_size(
    client: TestClient, bkt: Bucket, auth: dict[str, str]
) -> None:
    digest, size = _put_blob(bkt, b"ok")
    r = client.post(
        "/store/uploads/complete",
        json={"hash": digest, "size": size},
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
        json={"hash": digest, "size": size + 5},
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
