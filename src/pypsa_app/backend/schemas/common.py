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
    # Bounded here rather than left to the database: SQLite clamps a negative
    # offset and postgres raises, so the same request 200s or 500s depending on
    # the deployment. An unbounded limit is a way to ask for the whole table.
    offset: int = Field(0, ge=0)
    limit: int = Field(100, ge=1, le=500)
    sort_by: str | None = None
    # None means "not asked for", so the endpoint's own default direction can
    # apply. Defaulting to "asc" here made an explicit sort_dir indistinguishable
    # from an absent one, and the absent case won.
    sort_dir: Literal["asc", "desc"] | None = None


class FilteredListParams(PaginationParams):
    """Pagination + an optional FilterAst payload used by list endpoints."""

    filter_q: str | None = Field(
        None, description="JSON-encoded FilterAst (see backend.filters)."
    )
