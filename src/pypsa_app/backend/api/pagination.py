"""Shared pagination and sorting utilities for list endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Select, func, select

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class PaginationParams(BaseModel):
    # Bounded here rather than left to the database: SQLite clamps a negative
    # offset and postgres raises, so the same request 200s or 500s depending on
    # the deployment. An unbounded limit is a way to ask for the whole table.
    offset: int = Query(0, ge=0)
    limit: int = Query(100, ge=1, le=500)
    sort_by: str | None = None
    # None means "not asked for", so the endpoint's own default direction can
    # apply. Defaulting to "asc" here made an explicit sort_dir indistinguishable
    # from an absent one, and the absent case won.
    sort_dir: Literal["asc", "desc"] | None = Query(None)


class FilteredListParams(PaginationParams):
    """Pagination + an optional FilterAst payload used by list endpoints."""

    filter_q: str | None = Query(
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
        raise HTTPException(422, f"Cannot sort by {sort_col_name!r}")
    sort_col = getattr(model, sort_col_name)
    # An explicit sort_dir always wins. Without one, sorting by a named column
    # ascends, and the endpoint's default column uses its default direction —
    # newest first, which is not what "asc" would give.
    direction = params.sort_dir or ("asc" if params.sort_by else default_sort_dir)
    sort_col = sort_col.desc() if direction == "desc" else sort_col.asc()
    query = query.order_by(sort_col)

    query = query.offset(params.offset).limit(params.limit)
    return query, total
