"""A moto bucket behind the hub's store, for the publishing site's tests."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import boto3
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    import pytest

NAME = "store"
_BUCKET_USERS = (
    "pypsa_app.backend.services.projects.workdir",
    "pypsa_app.backend.services.store.access",
    "pypsa_app.backend.services.projects.publish",
    "pypsa_app.backend.workdir.paths",
)


def moto_bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    """A moto bucket every module that asks for the process bucket gets."""
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=NAME)
        client = Bucket(
            endpoint=None,
            name=NAME,
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )
        for module in _BUCKET_USERS:
            monkeypatch.setattr(f"{module}.bucket", lambda: client)
        # Presigned URLs are PUT over urllib, which moto does not intercept.
        monkeypatch.setattr(
            sys.modules["runner.plugin.pypsa_app_snapshot.publish"],
            "put_part",
            put_part_into(client),
        )
        yield client


def put_part_into(bucket: Bucket) -> Callable[..., None]:
    """A `put_part` that writes the part into `bucket` instead of over urllib."""

    def put_part(url: str, path: Path, offset: int, length: int, digest: str) -> None:
        del url
        with path.open("rb") as f:
            f.seek(offset)
            bucket.put_bytes(f"objects/{digest}", f.read(length))

    return put_part
