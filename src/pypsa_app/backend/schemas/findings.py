"""Findings back-channel bodies: the blocks of the session's plots-only report."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

FIGURE_ID_PATTERN = r"^[0-9a-f]{32}$"
FindingAction = Literal["added", "replaced", "removed"]
_HEADLINE_MAX = 120
_TEXT_MAX = 300


class FindingBlock(BaseModel):
    figure_id: str
    headline: str
    gist: str
    note: str | None = None


class FindingBlockCreate(BaseModel):
    figure_id: str = Field(pattern=FIGURE_ID_PATTERN)
    headline: str = Field(min_length=1, max_length=_HEADLINE_MAX)
    gist: str = Field(default="", max_length=_TEXT_MAX)
    note: str | None = Field(default=None, max_length=_TEXT_MAX)


class FindingBlockReplace(BaseModel):
    # A field left null keeps the block's current value.
    new_figure_id: str | None = Field(default=None, pattern=FIGURE_ID_PATTERN)
    headline: str | None = Field(default=None, min_length=1, max_length=_HEADLINE_MAX)
    gist: str | None = Field(default=None, max_length=_TEXT_MAX)
    note: str | None = Field(default=None, max_length=_TEXT_MAX)


class AgentFindingsResponse(BaseModel):
    # Null before the first block is added: nothing has created the row yet.
    report_id: UUID | None
    name: str
    blocks: list[FindingBlock]


class AgentFindingsMutated(BaseModel):
    report_id: UUID
    project_id: UUID
    name: str
    figure_id: str
    action: FindingAction
    blocks: list[FindingBlock]
