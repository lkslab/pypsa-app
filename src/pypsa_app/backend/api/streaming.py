"""Shared HTTP streaming helpers.

Below the route layer: any route that streams a local file back as a
download, or reads an incoming upload in chunks, uses these rather than
defining its own copy.
"""

import re
import urllib.parse
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from fastapi import UploadFile
from fastapi.responses import StreamingResponse

from pypsa_app.backend.errors import NotFoundError

if TYPE_CHECKING:
    from pypsa_app.backend.services.projects.workdir import WorkdirArchive


def iter_file(path: Path, chunk_size: int = 65536) -> Iterator[bytes]:
    """Yield a local file in chunks for a streaming download."""
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            yield chunk


def iter_upload_file(file: UploadFile, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yield an incoming upload in chunks."""
    while chunk := file.file.read(chunk_size):
        yield chunk


class _Sink:
    """An unseekable write target that returns what was written since the last take."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


def iter_zip(files: list[tuple[str, Path]], chunk_size: int = 65536) -> Iterator[bytes]:
    """Yield an uncompressed zip of `files` as it is built, with no temp file."""
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as archive:
        for name, path in files:
            with path.open("rb") as src:
                info = zipfile.ZipInfo.from_file(path, name)
                info.compress_type = zipfile.ZIP_STORED
                with archive.open(info, "w", force_zip64=True) as dest:
                    while chunk := src.read(chunk_size):
                        dest.write(chunk)
                        if data := sink.take():
                            yield data
            if data := sink.take():
                yield data
    if data := sink.take():
        yield data


def directory_download_response(archive: "WorkdirArchive") -> StreamingResponse:
    """Stream a workdir directory as an uncompressed `<dir>.zip` attachment."""
    filename = urllib.parse.quote(
        re.sub(r'[\x00-\x1f\x7f"\\;]', "_", f"{archive.name}.zip")
    )
    return StreamingResponse(
        iter_zip(archive.files),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


# A fixed map rather than `mimetypes`, whose registry varies by host. SVG is
# left out on purpose: served inline from the app origin, its script would run.
INLINE_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def file_download_response(
    file_path: Path, rel_path: str, output_format: Literal["text"] | None
) -> StreamingResponse:
    """Stream a workdir file as an attachment, or inline with ?format=text.

    Raster images (`INLINE_IMAGE_TYPES`) are always served inline with their
    image type, so a report can embed them. Shared by the project workdir and
    run output download routes so both sanitize the filename and set the
    disposition the same way.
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
    image_type = INLINE_IMAGE_TYPES.get(file_path.suffix.lower())
    if image_type is not None:
        return StreamingResponse(
            iter_file(file_path),
            media_type=image_type,
            headers={"Content-Disposition": f"inline; filename*=UTF-8''{filename}"},
        )
    return StreamingResponse(
        iter_file(file_path),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
