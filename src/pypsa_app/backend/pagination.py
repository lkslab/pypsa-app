"""Shared pagination and sorting utilities for list endpoints.

Below the API layer: services import this directly, and the API layer binds
`PaginationParams`/`FilteredListParams` as a query-parameter group through
`fastapi.Query()`, so this module itself carries no FastAPI import.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class PaginationError(DomainError):
    """A pagination request named a `sort_by` outside the allowed set."""

    status_code = 422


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


def list_meta(total: int, params: PaginationParams, count: int) -> dict[str, int]:
    """Build the `{total, offset, limit, count}` meta block for list responses."""
    return {
        "total": total,
        "offset": params.offset,
        "limit": params.limit,
        "count": count,
    }


def apply_pagination(
    query: Select[Any],
    model: type,
    params: PaginationParams,
    session: Session,
    allowed_sort_fields: set[str],
    default_sort: str = "created_at",
    default_sort_dir: Literal["asc", "desc"] = "desc",
) -> tuple[Select[Any], int]:
    """Apply sort + offset/limit to a query and return (query, total_count)."""
    total = (
        session.scalar(
            select(func.count()).select_from(query.order_by(None).subquery())
        )
        or 0
    )

    sort_col_name = params.sort_by or default_sort
    if sort_col_name not in allowed_sort_fields:
        msg = f"Cannot sort by {sort_col_name!r}"
        raise PaginationError(msg)
    sort_col = getattr(model, sort_col_name)
    # An explicit sort_dir always wins. Without one, sorting by a named column
    # ascends, and the endpoint's default column uses its default direction —
    # newest first, which is not what "asc" would give.
    direction = params.sort_dir or ("asc" if params.sort_by else default_sort_dir)
    sort_col = sort_col.desc() if direction == "desc" else sort_col.asc()
    query = query.order_by(sort_col)

    query = query.offset(params.offset).limit(params.limit)
    return query, total
