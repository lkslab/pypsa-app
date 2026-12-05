"""The store bucket tests run against: Garage when the session has one, else moto."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket
from tests.support import backends

if TYPE_CHECKING:
    from collections.abc import Iterator

_MOTO_NAME = "store"
_MOTO_KEY = "k"
_MOTO_SECRET = "s"
_MOTO_REGION = "us-east-1"
_PRESIGN_SECONDS = 600


def is_real() -> bool:
    return backends.current().s3_url is not None


def _coordinates() -> backends.S3Coordinates:
    url = backends.current().s3_url
    assert url is not None
    return backends.S3Coordinates.from_url(url)


def _worker_bucket_name() -> str:
    return f"store-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"


def _admin_client(bucket: Bucket) -> Any:
    """A raw client on the same server as `bucket`, for setup and teardown."""
    if not is_real():
        return boto3.client("s3", region_name=_MOTO_REGION)
    coords = _coordinates()
    return boto3.client(
        "s3",
        endpoint_url=coords.endpoint,
        aws_access_key_id=coords.access_key_id,
        aws_secret_access_key=coords.secret_access_key,
        region_name=coords.region,
        config=Config(s3={"addressing_style": "path"}),
    )


def _empty(client: Any, name: str) -> None:
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=name):
        keys = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
        if keys:
            client.delete_objects(Bucket=name, Delete={"Objects": keys})


def settings_for(bucket: Bucket) -> dict[str, object]:
    """The `store_bucket_*` settings that point at the same bucket as `bucket`."""
    if not is_real():
        return {
            "store_bucket_endpoint": None,
            "store_bucket_name": bucket.name,
            "store_bucket_access_key_id": _MOTO_KEY,
            "store_bucket_secret_access_key": _MOTO_SECRET,
            "store_bucket_region": _MOTO_REGION,
        }
    coords = _coordinates()
    return {
        "store_bucket_endpoint": coords.endpoint,
        "store_bucket_name": bucket.name,
        "store_bucket_access_key_id": coords.access_key_id,
        "store_bucket_secret_access_key": coords.secret_access_key,
        "store_bucket_region": coords.region,
    }


def drop_bucket(bucket: Bucket) -> None:
    """Empty and delete `bucket`, whichever leg it lives on."""
    client = _admin_client(bucket)
    _empty(client, bucket.name)
    client.delete_bucket(Bucket=bucket.name)


def _bucket_on(name: str, settings: dict[str, object]) -> Bucket:
    return Bucket(
        endpoint=settings["store_bucket_endpoint"],  # type: ignore[arg-type]
        name=name,
        access_key_id=settings["store_bucket_access_key_id"],  # type: ignore[arg-type]
        secret_access_key=settings["store_bucket_secret_access_key"],  # type: ignore[arg-type]
        region=settings["store_bucket_region"],  # type: ignore[arg-type]
        presign_seconds=_PRESIGN_SECONDS,
    )


@contextmanager
def store_bucket() -> Iterator[Bucket]:
    """An empty store bucket: this worker's Garage bucket, or a fresh moto one.

    The Garage bucket is created if missing and emptied at every entry, so a test
    that crashed or dropped it cannot leak into the next.
    """
    if not is_real():
        with mock_aws():
            boto3.client("s3", region_name=_MOTO_REGION).create_bucket(
                Bucket=_MOTO_NAME
            )
            yield Bucket(
                endpoint=None,
                name=_MOTO_NAME,
                access_key_id=_MOTO_KEY,
                secret_access_key=_MOTO_SECRET,
                region=_MOTO_REGION,
                presign_seconds=_PRESIGN_SECONDS,
            )
        return
    coords = _coordinates()
    name = _worker_bucket_name()
    bucket = _bucket_on(
        name,
        {
            "store_bucket_endpoint": coords.endpoint,
            "store_bucket_access_key_id": coords.access_key_id,
            "store_bucket_secret_access_key": coords.secret_access_key,
            "store_bucket_region": coords.region,
        },
    )
    client = _admin_client(bucket)
    try:
        client.create_bucket(Bucket=name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {
            "BucketAlreadyOwnedByYou",
            "BucketAlreadyExists",
        }:
            raise
    _empty(client, name)
    yield bucket
