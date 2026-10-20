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


def str_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """Create SQLAlchemy Enum that stores enum values as native PostgreSQL enum."""
    return Enum(
        enum_cls,
        name=name,
        native_enum=True,
        values_callable=lambda e: [m.value for m in e],
    )
