"""Bucket client against moto."""

import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket, ChunkList, Part
from pypsa_app.backend.settings import Settings
from tests.support.bucket import put_chunked

DIGEST = "a" * 64
NAME = "store"


@pytest.fixture
def bucket():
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


def test_from_settings_none_without_bucket() -> None:
    assert Bucket.from_settings(Settings(mode="local")) is None


def test_from_settings_builds_bucket() -> None:
    s = Settings(
        mode="server",
        database_url="postgresql+psycopg2://u:p@h/db",
        redis_url="redis://h/0",
        store_bucket_endpoint="http://garage:3900",
        store_bucket_name=NAME,
        store_bucket_access_key_id="k",
        store_bucket_secret_access_key="s",
    )
    assert isinstance(Bucket.from_settings(s), Bucket)


def test_from_settings_raises_on_a_none_setting() -> None:
    class Enabled(Settings):
        @property
        def store_bucket_enabled(self) -> bool:
            return True

    s = Enabled(
        mode="server",
        database_url="postgresql+psycopg2://u:p@h/db",
        redis_url="redis://h/0",
        store_bucket_endpoint="http://garage:3900",
        store_bucket_name=NAME,
        store_bucket_access_key_id="k",
        store_bucket_secret_access_key="s",
    )
    broken = s.model_copy(update={"store_bucket_name": None})
    with pytest.raises(RuntimeError, match="store_bucket_enabled"):
        Bucket.from_settings(broken)


def test_head_absent_is_none(bucket: Bucket) -> None:
    assert bucket.head(DIGEST) is None


def test_put_then_head_gives_size(bucket: Bucket) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"hello")
    assert bucket.head(DIGEST) == 5


def test_download_and_delete(bucket: Bucket, tmp_path: Path) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"hello")
    dest = tmp_path / "out"
    bucket.download(DIGEST, dest)
    assert dest.read_bytes() == b"hello"
    bucket.delete(DIGEST)
    assert bucket.head(DIGEST) is None


def test_presigned_urls_carry_the_object_key(bucket: Bucket) -> None:
    for url in (bucket.presign_get(DIGEST), bucket.presign_put(DIGEST)):
        assert f"/{NAME}/objects/{DIGEST}" in url


def test_presigned_put_signs_the_checksum_of_the_digest(bucket: Bucket) -> None:
    query = parse_qs(urlsplit(bucket.presign_put(DIGEST)).query)
    assert query["X-Amz-SignedHeaders"] == ["host;x-amz-checksum-sha256"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_put_bytes_get_bytes_round_trip_outside_objects(bucket: Bucket) -> None:
    assert bucket.get_bytes("index/pointers/x/y.json") is None
    bucket.put_bytes("index/pointers/x/y.json", b"{}")
    bucket.put_bytes("index/pointers/x/z.json", b"[]")
    assert bucket.get_bytes("index/pointers/x/y.json") == b"{}"
    assert bucket.list_keys("index/pointers/x/") == [
        "index/pointers/x/y.json",
        "index/pointers/x/z.json",
    ]
    assert bucket.list_keys("nothing/") == []


def test_list_keys_pages_past_a_thousand(bucket: Bucket) -> None:
    for i in range(1001):
        bucket.put_bytes(f"many/{i:04d}", b"")
    assert len(bucket.list_keys("many/")) == 1001


def test_head_blob_sizes_a_chunked_blob_from_its_list(bucket: Bucket) -> None:
    assert bucket.head_blob(DIGEST) is None
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    assert bucket.head(digest) is None
    assert bucket.head_blob(digest) == 10
    bucket.put_bytes(f"objects/{DIGEST}", b"xyz")
    assert bucket.head_blob(DIGEST) == 3


def test_chunk_list_round_trips(bucket: Bucket) -> None:
    assert bucket.chunk_list(DIGEST) is None
    digest = put_chunked(bucket, [b"aaaa", b"bb"])
    assert bucket.chunk_list(digest) == ChunkList(
        size=6,
        part_size=4,
        parts=(Part(sha(b"aaaa"), 4), Part(sha(b"bb"), 2)),
    )


def test_iter_blob_streams_a_single_object_and_each_part(bucket: Bucket) -> None:
    bucket.put_bytes(f"objects/{DIGEST}", b"single")
    assert b"".join(bucket.iter_blob(DIGEST)) == b"single"
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    assert b"".join(bucket.iter_blob(digest)) == b"aaaabbbbcc"


def test_download_reassembles_a_chunked_blob(bucket: Bucket, tmp_path: Path) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    dest = tmp_path / "out"
    bucket.download(digest, dest)
    assert dest.read_bytes() == b"aaaabbbbcc"
