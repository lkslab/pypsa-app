"""Schemas for the agent artifact back-channel: report.md, tracker.yaml, bundle.yaml."""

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
