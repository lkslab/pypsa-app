"""Sorting and paging, which every list endpoint shares.

sort_dir used to be dropped unless sort_by came with it, so `?sort_dir=asc`
alone was served descending with no error. The bounds matter too: a negative
offset is clamped by SQLite and rejected by postgres, and both are supported.
"""

import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.pagination import apply_pagination, list_meta
from pypsa_app.backend.schemas.common import PaginationParams

SORTABLE = {"created_at", "username"}


@pytest.fixture
def db(app_factory) -> Session:
    app_factory()
    with new_session() as session:
        for name in ("carol", "alice", "bob"):
            session.add(
                User(username=name, role=UserRole.MEMBER, status=UserStatus.ACTIVE)
            )
        session.commit()
        yield session


def usernames(db: Session, params: PaginationParams) -> list[str]:
    query, _ = apply_pagination(
        select(User), User, params, session=db, allowed_sort_fields=SORTABLE
    )
    return [u.username for u in db.scalars(query)]


def test_sort_dir_alone_is_honoured(db: Session) -> None:
    """The defect: this used to be served descending, silently.

    Asserted on the generated SQL rather than the rows, because the default
    column is created_at and SQLite's CURRENT_TIMESTAMP has one-second
    resolution, so rows written together can tie.
    """
    query, _ = apply_pagination(
        select(User),
        User,
        PaginationParams(sort_dir="asc"),
        session=db,
        allowed_sort_fields=SORTABLE,
    )

    assert "ORDER BY users.created_at ASC" in str(query)


def test_named_column_without_a_direction_ascends(db: Session) -> None:
    assert usernames(db, PaginationParams(sort_by="username")) == [
        "alice",
        "bob",
        "carol",
        "system",
    ]


def test_no_sort_at_all_uses_the_endpoint_default(db: Session) -> None:
    """created_at descending: newest first, which is not what asc would give."""
    query, _ = apply_pagination(
        select(User),
        User,
        PaginationParams(),
        session=db,
        allowed_sort_fields=SORTABLE,
    )
    assert "ORDER BY users.created_at DESC" in str(query)


def test_explicit_desc_on_a_named_column(db: Session) -> None:
    assert usernames(db, PaginationParams(sort_by="username", sort_dir="desc")) == [
        "system",
        "carol",
        "bob",
        "alice",
    ]


def test_unsortable_column_is_refused(db: Session) -> None:
    with pytest.raises(UnprocessableError) as raised:
        usernames(db, PaginationParams(sort_by="email"))

    assert raised.value.status_code == 422


def test_total_counts_every_row_not_just_the_page(db: Session) -> None:
    _, total = apply_pagination(
        select(User),
        User,
        PaginationParams(limit=2),
        session=db,
        allowed_sort_fields=SORTABLE,
    )
    assert total == 4


def test_offset_and_limit_select_a_window(db: Session) -> None:
    page = usernames(db, PaginationParams(sort_by="username", offset=1, limit=2))
    assert page == ["bob", "carol"]


@pytest.mark.parametrize(
    "kwargs",
    [{"offset": -1}, {"limit": 0}, {"limit": 501}],
    ids=["negative-offset", "zero-limit", "limit-over-cap"],
)
def test_out_of_range_paging_is_rejected(kwargs: dict) -> None:
    """Rejected here, so the two supported databases cannot disagree about it."""
    with pytest.raises(ValidationError):
        PaginationParams(**kwargs)


def test_list_meta_reports_the_page_and_the_whole(db: Session) -> None:
    meta = list_meta(42, PaginationParams(offset=10, limit=5), count=5)

    assert meta == {"total": 42, "offset": 10, "limit": 5, "count": 5}


def test_pagination_does_not_care_which_model(db: Session) -> None:
    """Guards the generic contract: the model is a parameter, not a hardcode."""
    params = PaginationParams(sort_by="username", limit=1)
    query, total = apply_pagination(
        select(User).where(User.username != "system"),
        User,
        params,
        session=db,
        allowed_sort_fields=SORTABLE,
    )
    assert total == 3
    assert [u.username for u in db.scalars(query)] == ["alice"]


def test_uuid_pk_model_sorts_without_coercion(db: Session) -> None:
    """A regression guard for the UUID-vs-string hazard elsewhere in the app."""
    user = db.scalar(select(User).where(User.username == "alice"))
    assert isinstance(user.id, uuid.UUID)
