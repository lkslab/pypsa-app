"""Streaming an incoming network file to disk under a size limit.

Shared by every path that hands the app someone else's bytes rather than a
path it can read directly: the upload route, URL ingest, and the agent's
figure delivery.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import PayloadTooLargeError
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


def make_temp_path(user_id: uuid.UUID | str, suffix: str) -> Path:
    """Allocate a user-scoped temp path for an incoming network file.

    Keeps ``suffix`` so that pypsa, which dispatches on the file name, reads the
    temp copy with the same reader it would have used on the original.
    """
    user_dir = settings.networks_path / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir / f"_upload_{uuid.uuid4().hex}{suffix.lower()}"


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
