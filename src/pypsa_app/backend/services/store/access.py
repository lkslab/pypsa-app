"""The bucket as the store services see it."""

from pypsa_app.backend.bucket import Bucket, bucket


def require_bucket() -> Bucket:
    """The configured bucket, which the router needs to be mounted."""
    b = bucket()
    assert b is not None, "store routes are mounted only with a bucket"  # noqa: S101
    return b
