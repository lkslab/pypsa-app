"""The tiered store over a directory store and a moto bucket."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.bucket.tiered import TieredStore
from runner.contentstore import BUSY, DirectoryStore, Fill
from tests.support.bucket import put_chunked

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NAME = "store"
DATA = b"hello bucket"
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def bucket() -> Iterator[Bucket]:
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=NAME)
        yield Bucket(
            endpoint=None,
            name=NAME,
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )


@pytest.fixture
def local(tmp_path: Path) -> DirectoryStore:
    return DirectoryStore(tmp_path / "store")


@pytest.fixture
def tiered(local: DirectoryStore, bucket: Bucket) -> TieredStore:
    return TieredStore(local, bucket)


def publish(bucket: Bucket, data: bytes = DATA) -> str:
    digest = hashlib.sha256(data).hexdigest()
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{digest}", Body=data)
    return digest


def test_has_is_local_or_bucket_and_holds_is_local(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket, tmp_path: Path
) -> None:
    assert not tiered.has(DIGEST)
    publish(bucket)
    assert tiered.has(DIGEST)
    assert not tiered.holds(DIGEST)
    src = tmp_path / "f"
    src.write_bytes(b"other")
    other = local.put(src)
    assert tiered.has(other)
    assert tiered.holds(other)


def test_size_prefers_local_then_bucket(tiered: TieredStore, bucket: Bucket) -> None:
    assert tiered.size(DIGEST) is None
    publish(bucket)
    assert tiered.size(DIGEST) == len(DATA)


def test_begin_pulls_a_bucket_blob_under_the_claim(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    publish(bucket)
    assert tiered.begin(DIGEST) is None
    assert local.has(DIGEST)
    assert local.open(DIGEST).read() == DATA
    assert not list(local.local_path(DIGEST).parent.glob("*.partial"))


def test_begin_on_a_miss_hands_back_the_fill_for_the_mirror(
    tiered: TieredStore, local: DirectoryStore
) -> None:
    got = tiered.begin(DIGEST)
    assert isinstance(got, Fill)
    got.close()
    assert not local.has(DIGEST)


def test_begin_nonblocking_is_busy_while_claimed(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    publish(bucket)
    held = local.begin(DIGEST)
    assert isinstance(held, Fill)
    assert tiered.begin(DIGEST, wait=False) is BUSY
    held.close()


def test_begin_discards_a_blob_that_does_not_hash_to_its_key(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"tampered")
    got = tiered.begin(DIGEST)
    assert isinstance(got, Fill)
    got.close()
    assert not local.has(DIGEST)
    assert not list(local.tmp_dir().glob("*"))


def test_local_path_and_open_materialize_a_bucket_blob(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    publish(bucket)
    path = tiered.local_path(DIGEST)
    assert path == local.local_path(DIGEST)
    assert path.read_bytes() == DATA


def test_open_materializes_a_bucket_blob(tiered: TieredStore, bucket: Bucket) -> None:
    publish(bucket)
    with tiered.open(DIGEST) as f:
        assert f.read() == DATA


def test_put_stays_local(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket, tmp_path: Path
) -> None:
    src = tmp_path / "f"
    src.write_bytes(b"fresh")
    digest = tiered.put(src)
    assert local.has(digest)
    assert bucket.head(digest) is None
    assert tiered.tmp_dir() == local.tmp_dir()


def test_a_chunked_blob_reassembles_through_the_store_to_its_hash(
    tiered: TieredStore, bucket: Bucket
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    assert tiered.size(digest) == 10
    assert tiered.local_path(digest).read_bytes() == b"aaaabbbbcc"
    assert tiered.holds(digest)


def test_reassembly_rejects_a_part_with_corrupted_bytes(
    tiered: TieredStore, bucket: Bucket
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    bucket.put_bytes(f"objects/{hashlib.sha256(parts[1]).hexdigest()}", b"bbXb")
    assert isinstance(tiered.begin(digest), Fill)
    assert not tiered.holds(digest)


def test_a_missing_part_falls_back_like_a_corrupted_one(
    tiered: TieredStore, bucket: Bucket
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    chunk = hashlib.sha256(parts[1]).hexdigest()
    bucket._client.delete_object(Bucket=NAME, Key=f"objects/{chunk}")
    got = tiered.begin(digest)
    assert isinstance(got, Fill)
    got.close()
    assert not tiered.holds(digest)
    assert not list(tiered.tmp_dir().glob("*"))
