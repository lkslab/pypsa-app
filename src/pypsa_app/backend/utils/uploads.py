"""Streaming an incoming file to disk under a size limit.

Shared by every path that hands the app someone else's bytes rather than a
path it can read directly: the upload route, URL ingest, and the agent's workdir
writes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import PayloadTooLargeError
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


def max_upload_bytes() -> int:
    """The configured upload size limit in bytes."""
    return settings.max_upload_size_mb * 1024 * 1024


def stream_to_file_with_limit(
    chunks: Iterable[bytes], dest: Path, max_bytes: int
) -> int:
    """Stream chunks to file, raise `PayloadTooLargeError` if `max_bytes` exceeded."""
    bytes_written = 0
    with dest.open("wb") as f:
        for chunk in chunks:
            if not chunk:
                continue
            bytes_written += len(chunk)
            if bytes_written > max_bytes:
                msg = f"File too large. Maximum: {settings.max_upload_size_mb} MB"
                raise PayloadTooLargeError(msg)
            f.write(chunk)
    return bytes_written
