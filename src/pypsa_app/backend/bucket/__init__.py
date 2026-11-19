"""The shared content store bucket, one client per process."""

from __future__ import annotations

from functools import cache

from pypsa_app.backend import settings
from pypsa_app.backend.bucket.client import Bucket


@cache
def bucket() -> Bucket | None:
    """The process-cached bucket client, None when no bucket is configured."""
    return Bucket.from_settings(settings.current())


__all__ = ["Bucket", "bucket"]
