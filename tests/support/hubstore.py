"""A store bucket behind the hub's store, for the publishing site's tests."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from tests.support import s3

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    import pytest

    from pypsa_app.backend.bucket.client import Bucket

_BUCKET_USERS = (
    "pypsa_app.backend.services.projects.workdir",
    "pypsa_app.backend.services.store.access",
    "pypsa_app.backend.services.projects.publish",
    "pypsa_app.backend.workdir.paths",
)


def hub_bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    """A store bucket every module that asks for the process bucket gets."""
    with s3.store_bucket() as client:
        for module in _BUCKET_USERS:
            monkeypatch.setattr(f"{module}.bucket", lambda: client)
        if not s3.is_real():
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
