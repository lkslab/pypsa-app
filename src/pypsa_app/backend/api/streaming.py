"""Shared HTTP streaming helpers.

Below the route layer: any route that streams a local file back as a
download, or reads an incoming upload in chunks, uses these rather than
defining its own copy.
"""

import re
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from fastapi import UploadFile
from fastapi.responses import StreamingResponse

from pypsa_app.backend.errors import NotFoundError


def iter_file(path: Path, chunk_size: int = 65536) -> Iterator[bytes]:
    """Yield a local file in chunks for a streaming download."""
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            yield chunk


def iter_upload_file(file: UploadFile, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yield an incoming upload in chunks."""
    while chunk := file.file.read(chunk_size):
        yield chunk


def file_download_response(
    file_path: Path, rel_path: str, output_format: Literal["text"] | None
) -> StreamingResponse:
    """Stream a workdir file as an attachment, or inline with ?format=text.

    Shared by the project workdir and run output download routes so both
    sanitize the filename and set the disposition the same way.
    """
    if not file_path.is_file():
        msg = "File not found"
        raise NotFoundError(msg)
    if output_format == "text":
        return StreamingResponse(
            iter_file(file_path),
            media_type="text/plain",
            headers={"Content-Disposition": "inline"},
        )
    filename = urllib.parse.quote(
        re.sub(r'[\x00-\x1f\x7f"\\;]', "_", rel_path.rsplit("/", 1)[-1])
    )
    return StreamingResponse(
        iter_file(file_path),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
