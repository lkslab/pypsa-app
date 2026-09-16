"""Schemas for the agent artifact back-channel: report.md, tracker.yaml,
bundle.yaml, and the session's authored files."""

from pydantic import BaseModel, Field

from pypsa_app.backend.referee.verdict import Verdict


class ArtifactContent(BaseModel):
    name: str
    content: str


class ArtifactWrite(BaseModel):
    content: str = Field(max_length=200_000)


class ArtifactEdit(BaseModel):
    old_string: str = Field(min_length=1, max_length=200_000)
    new_string: str = Field(max_length=200_000)


class ArtifactVerdict(BaseModel):
    name: str
    verdict: Verdict


class SessionFileWrite(BaseModel):
    content: str = Field(max_length=4_000_000)


class SessionFileContent(BaseModel):
    # Session-relative, as the bundle's `data` changes name it under `source`.
    path: str
    content: str


class SessionFileEntry(BaseModel):
    path: str
    size: int


class SessionFileWritten(BaseModel):
    path: str
    bytes_written: int


class SessionFileList(BaseModel):
    files: list[SessionFileEntry]
