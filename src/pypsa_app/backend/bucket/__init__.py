"""The shared content store bucket, one client per process."""

from __future__ import annotations

from pypsa_app.backend import settings
from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.process_state import Holder

client: Holder[Bucket | None] = Holder(lambda: Bucket.from_settings(settings.current()))


def bucket() -> Bucket | None:
    """The process-wide bucket client, None when no bucket is configured."""
    return client.current()


__all__ = ["Bucket", "bucket", "client"]
