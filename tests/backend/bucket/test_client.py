"""Bucket client against moto."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.settings import Settings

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
    assert (
        Bucket.from_settings(
            Settings(
                mode="server",
                database_url="postgresql+psycopg2://u:p@h/db",
                redis_url="redis://h/0",
            )
        )
        is None
    )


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
