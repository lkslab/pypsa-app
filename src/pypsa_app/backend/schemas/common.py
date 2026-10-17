"""Common response schemas shared across routes"""

from typing import Literal

from pydantic import BaseModel, Field


class ListMeta(BaseModel):
    """List endpoint metadata: pagination offsets and counts."""

    total: int
    offset: int
    limit: int
    count: int


class MessageResponse(BaseModel):
    message: str


class PaginationParams(BaseModel):
    # Bounded here because SQLite clamps a negative offset and postgres raises.
    offset: int = Field(0, ge=0)
    limit: int = Field(100, ge=1, le=500)
    sort_by: str | None = None
    # None lets the endpoint's own default direction apply.
    sort_dir: Literal["asc", "desc"] | None = None


class FilteredListParams(PaginationParams):
    """Pagination plus an optional FilterAst payload used by list endpoints."""

    filter_q: str | None = Field(
        None, description="JSON-encoded FilterAst (see backend.filters)."
    )
