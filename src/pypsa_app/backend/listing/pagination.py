"""Pagination and sorting utilities for list endpoints, free of FastAPI imports."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import Select, func, select

from pypsa_app.backend.errors import UnprocessableError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.common import PaginationParams


def list_meta(total: int, params: PaginationParams, count: int) -> dict[str, int]:
    """Build the `{total, offset, limit, count}` meta block for list responses."""
    return {
        "total": total,
        "offset": params.offset,
        "limit": params.limit,
        "count": count,
    }


def apply_pagination(  # noqa: PLR0913
    query: Select[Any],
    model: type,
    params: PaginationParams,
    session: Session,
    allowed_sort_fields: set[str],
    default_sort: str = "created_at",
    default_sort_dir: Literal["asc", "desc"] = "desc",
    *,
    sort_expressions: Mapping[str, ColumnElement[Any]] | None = None,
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
        raise UnprocessableError(msg)
    sort_col = (sort_expressions or {}).get(sort_col_name)
    if sort_col is None:
        sort_col = getattr(model, sort_col_name)
    # An explicit sort_dir always wins. Without one, sorting by a named column
    # ascends, and the endpoint's default column uses its default direction —
    # newest first, which is not what "asc" would give.
    direction = params.sort_dir or ("asc" if params.sort_by else default_sort_dir)
    sort_col = sort_col.desc() if direction == "desc" else sort_col.asc()
    query = query.order_by(sort_col)

    query = query.offset(params.offset).limit(params.limit)
    return query, total
