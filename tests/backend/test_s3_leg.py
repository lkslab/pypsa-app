"""The store bucket acts alike over Garage and moto, bar the presigned PUT."""

import hashlib
from pathlib import Path

import pytest

from runner.plugin.pypsa_app_snapshot.client import StoreError, put_part
from tests.support import s3
from tests.support.hubstore import put_part_into

PAYLOAD = b"a small payload for the store bucket"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


@pytest.fixture
def part(tmp_path: Path) -> Path:
    path = tmp_path / "part"
    path.write_bytes(PAYLOAD)
    return path


def test_a_presigned_put_lands_in_the_bucket(part: Path) -> None:
    with s3.store_bucket() as bucket:
        url = bucket.presign_put(DIGEST)
        if s3.is_real():
            put_part(url, part, 0, len(PAYLOAD), DIGEST)
        else:
            put_part_into(bucket)(url, part, 0, len(PAYLOAD), DIGEST)
        assert bucket.get_bytes(f"objects/{DIGEST}") == PAYLOAD
        assert bucket.head(DIGEST) == len(PAYLOAD)


@pytest.mark.skipif(not s3.is_real(), reason="moto does not check the checksum header")
def test_a_body_with_the_wrong_digest_is_refused(part: Path) -> None:
    other = hashlib.sha256(b"something else").hexdigest()
    with s3.store_bucket() as bucket:
        url = bucket.presign_put(other)
        with pytest.raises(StoreError):
            put_part(url, part, 0, len(PAYLOAD), other)
        assert bucket.head(other) is None


@pytest.mark.skipif(s3.is_real(), reason="only moto lacks a listening endpoint")
def test_the_urllib_put_does_not_reach_moto(part: Path) -> None:
    with s3.store_bucket() as bucket:
        url = bucket.presign_put(DIGEST)
        with pytest.raises(StoreError):
            put_part(url, part, 0, len(PAYLOAD), DIGEST)
        assert bucket.head(DIGEST) is None


def test_the_bucket_is_emptied_at_every_entry() -> None:
    with s3.store_bucket() as bucket:
        bucket.put_bytes("objects/leftover", b"x")
    if s3.is_real():
        with s3.store_bucket() as bucket:
            assert bucket.get_bytes("objects/leftover") is None


def test_settings_match_the_client() -> None:
    with s3.store_bucket() as bucket:
        settings = s3.settings_for(bucket)
        assert settings["store_bucket_name"] == bucket.name
