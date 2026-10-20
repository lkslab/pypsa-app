"""The declarative base and the column helpers every table module shares."""

import enum
from datetime import UTC, datetime

from sqlalchemy import Enum
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC, matching the TIMESTAMP WITHOUT TIME ZONE columns.

    Stamped in Python because a report's updated_at is its optimistic-concurrency token
    and SQLite's CURRENT_TIMESTAMP has second resolution.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def str_enum(enum_cls: type[enum.Enum]) -> Enum:
    """Store an enum's values as a VARCHAR(32), never a native database enum.

    The database is private to this app and every write path is typed, so a native
    type only adds an ``ALTER TYPE ... ADD VALUE`` per member, members that cannot
    be removed and additions unusable in their own transaction. Revisit only if a
    second writer appears.
    """
    return Enum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda e: [m.value for m in e],
    )
