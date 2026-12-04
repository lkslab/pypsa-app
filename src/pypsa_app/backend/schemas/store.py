"""Request and response bodies of the shared store API."""

import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class StoreFile(BaseModel):
    """One blob of a pointer; ``path`` is empty for a single-file pointer."""

    path: str = Field(max_length=512)
    hash: Digest
    size: int = Field(ge=0)


class PointerWrite(BaseModel):
    files: list[StoreFile] = Field(min_length=1)


class PointerResponse(BaseModel):
    files: list[StoreFile]
    created_at: datetime


class PointerWritten(BaseModel):
    written: bool


class UploadRequest(BaseModel):
    hash: Digest
    size: int = Field(ge=0)
    # The project a session caller uploads for, a run token carries its own.
    project_id: uuid.UUID | None = None


class UploadPresent(BaseModel):
    state: Literal["present"] = "present"


class UploadSingle(BaseModel):
    state: Literal["single"] = "single"
    url: str


class UploadChunked(BaseModel):
    state: Literal["chunked"] = "chunked"
    part_size: int


class UploadParts(BaseModel):
    """The part hashes of a blob above the part size, in order."""

    hash: Digest
    size: int = Field(ge=0)
    parts: list[Digest]
    project_id: uuid.UUID | None = None


class UploadPartUrls(BaseModel):
    """One presigned PUT per part; null where the part is already stored."""

    urls: list[str | None]


class UploadComplete(BaseModel):
    """Finish an upload; ``parts`` is set for a chunked blob."""

    hash: Digest
    size: int = Field(ge=0)
    parts: list[Digest] | None = None
    project_id: uuid.UUID | None = None


SnapshotCauseName = Literal["run", "turn", "upload", "write", "backfill"]


class SnapshotFile(BaseModel):
    """One file of a snapshot with the metadata that restores it."""

    path: str = Field(max_length=512)
    hash: Digest
    size: int = Field(ge=0)
    mtime_ns: int | None = None
    mode: int | None = None


class SnapshotPublish(BaseModel):
    """A snapshot request, exactly one of ``version`` and ``base_version``.

    ``version`` is the exact next version. ``base_version`` is a proposal the hub
    merges by path ownership, 0 meaning from nothing.
    """

    version: int | None = Field(None, ge=1)
    base_version: int | None = Field(None, ge=0)
    bundle_hash: Digest | None = None
    refs_digest: Digest | None = None
    origin_url: str | None = None
    pinned_ref: str | None = None
    run_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    cause: SnapshotCauseName
    files: list[SnapshotFile]

    @model_validator(mode="after")
    def _one_of_version_and_base(self) -> Self:
        if (self.version is None) == (self.base_version is None):
            msg = "send exactly one of version and base_version"
            raise ValueError(msg)
        return self


class SnapshotPublished(BaseModel):
    """The version now current for the request, ``written`` false for a replay."""

    version: int
    written: bool
    merged: bool = False


class SnapshotResponse(BaseModel):
    project_id: uuid.UUID
    version: int
    bundle_hash: str | None
    refs_digest: str | None
    origin_url: str | None
    pinned_ref: str | None
    base_version: int
    run_id: uuid.UUID | None
    message_id: uuid.UUID | None
    cause: SnapshotCauseName
    created_at: datetime
    files: list[SnapshotFile]
