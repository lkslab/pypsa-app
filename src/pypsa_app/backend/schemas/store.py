"""Request and response bodies of the shared store API."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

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


class UploadPresent(BaseModel):
    state: Literal["present"] = "present"


class UploadSingle(BaseModel):
    state: Literal["single"] = "single"
    url: str


class UploadMultipart(BaseModel):
    state: Literal["multipart"] = "multipart"
    upload_id: str
    part_size: int
    urls: list[str]


class UploadPart(BaseModel):
    number: int = Field(ge=1, le=10000)
    etag: str


class UploadComplete(BaseModel):
    hash: Digest
    size: int = Field(ge=0)
    upload_id: str | None = None
    parts: list[UploadPart] = Field(default_factory=list, max_length=10000)
