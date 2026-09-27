"""Feedback service: rate/clear a message, submit a report, list and hydrate.

The only module writing `Feedback` rows. A rating upserts on `(user_id,
message_id)` and carries a capped conversation snapshot; a report carries
neither a message nor a snapshot.
"""

import json
from datetime import datetime
from typing import Any, get_args
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.filters import FieldMap, FieldSpec, apply_filter_to_query
from pypsa_app.backend.models import AgentMessage, AgentSession, Feedback, User
from pypsa_app.backend.pagination import FilteredListParams, apply_pagination, list_meta
from pypsa_app.backend.schemas.feedback import (
    FeedbackCreate,
    FeedbackKind,
    RatingRequest,
)

SNAPSHOT_MAX_BYTES = 256_000
PART_STRING_MAX = 2_000

_FEEDBACK_KINDS = get_args(FeedbackKind)


class FeedbackError(DomainError):
    """A feedback action was refused. Status is per refusal."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


def coerce_kind(s: str) -> str:
    """Case-insensitive string-to-kind coercer for `Feedback.kind`'s plain
    string column, mirroring `enum_coercer` in `filters/sqla.py`."""
    target = s.casefold()
    if target not in _FEEDBACK_KINDS:
        msg = f"{s!r} is not a valid feedback kind"
        raise ValueError(msg)
    return target


_FEEDBACK_FIELD_MAP: FieldMap = {"kind": FieldSpec(Feedback.kind, coerce_kind)}


def _own_session(db: Session, user: User, session_id: UUID) -> AgentSession:
    """The session, 404 unless the caller created it. Private even to admins,
    same rule as the agent routes' own `_own_session`."""
    session = db.get(AgentSession, session_id)
    if session is None or session.user_id != user.id:
        raise FeedbackError(404, "Session not found")
    return session


def _truncate_parts(value: Any) -> Any:
    """Recursively cut every `str` leaf over `PART_STRING_MAX` to that length,
    with a trailing `…` marker. Dicts and lists are walked, other leaves pass
    through unchanged."""
    if isinstance(value, str):
        if len(value) > PART_STRING_MAX:
            return value[:PART_STRING_MAX] + "…"
        return value
    if isinstance(value, dict):
        return {key: _truncate_parts(v) for key, v in value.items()}
    if isinstance(value, list):
        return [_truncate_parts(v) for v in value]
    return value


def build_snapshot(session: AgentSession, upto: AgentMessage) -> dict[str, Any]:
    """The conversation snapshot for a rating: `session.messages` ordered by
    `created_at` up to and including `upto`, string leaves truncated, then
    trimmed from the oldest message until the JSON encoding fits
    `SNAPSHOT_MAX_BYTES`. The rated message is never dropped."""
    ordered = sorted(session.messages, key=lambda m: m.created_at)
    cutoff = next(i for i, m in enumerate(ordered) if m.id == upto.id)
    kept = ordered[: cutoff + 1]

    messages = [
        {"role": m.role, "status": m.status, "parts": _truncate_parts(m.parts)}
        for m in kept
    ]

    def _encoded_size() -> int:
        payload = {"version": 1, "model": session.model, "messages": messages}
        return len(json.dumps(payload).encode())

    while len(messages) > 1 and _encoded_size() > SNAPSHOT_MAX_BYTES:
        messages.pop(0)

    return {"version": 1, "model": session.model, "messages": messages}


def rate_message(
    db: Session, user: User, session_id: UUID, message_id: UUID, body: RatingRequest
) -> Feedback:
    """Upsert a rating on a complete assistant message, snapshotting the
    conversation at rating time."""
    session = _own_session(db, user, session_id)
    message = db.get(AgentMessage, message_id)
    if message is None or message.session_id != session.id:
        raise FeedbackError(404, "Message not found")
    if message.role != "assistant" or message.status != "complete":
        raise FeedbackError(422, "Only a complete assistant message can be rated")

    snapshot = build_snapshot(session, message)

    row = db.scalar(
        select(Feedback).where(
            Feedback.user_id == user.id, Feedback.message_id == message_id
        )
    )
    if row is None:
        row = Feedback(user_id=user.id, kind="rating", message_id=message_id)
        db.add(row)

    row.rating = body.rating
    row.tags = list(body.tags)
    row.comment = body.comment
    row.snapshot = snapshot

    db.commit()
    db.refresh(row)
    return row


def clear_rating(db: Session, user: User, session_id: UUID, message_id: UUID) -> None:
    """Delete the caller's rating on a message, if any. Idempotent: a no-op
    when there is none."""
    _own_session(db, user, session_id)
    row = db.scalar(
        select(Feedback).where(
            Feedback.user_id == user.id, Feedback.message_id == message_id
        )
    )
    if row is not None:
        db.delete(row)
        db.commit()


def submit_feedback(db: Session, user: User, body: FeedbackCreate) -> Feedback:
    """Create a general report row, unattached to any message."""
    row = Feedback(
        user_id=user.id,
        kind=body.kind,
        comment=body.comment,
        context=body.context.model_dump(mode="json"),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_feedback_page(
    db: Session, filters: FilteredListParams, *, after: datetime | None
) -> tuple[list[tuple[Feedback, str]], dict[str, int]]:
    """Paginated feedback rows joined with the owner's username, newest first
    by default. `after` restricts to rows created since a given time."""
    query = select(Feedback, User.username).join(User, Feedback.user_id == User.id)
    query = apply_filter_to_query(query, filters.filter_q, _FEEDBACK_FIELD_MAP)
    if after is not None:
        query = query.where(Feedback.created_at > after)

    paged_query, total = apply_pagination(
        query,
        Feedback,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "kind", "rating"},
    )
    rows = [(feedback, username) for feedback, username in db.execute(paged_query)]

    return rows, list_meta(total, filters, len(rows))


def ratings_for_session(db: Session, user: User, session_id: UUID) -> dict[UUID, int]:
    """The caller's own ratings in a session, `message_id` -> `rating`, for
    the messages route to hydrate onto its response."""
    message_ids = select(AgentMessage.id).where(AgentMessage.session_id == session_id)
    rows = db.execute(
        select(Feedback.message_id, Feedback.rating).where(
            Feedback.user_id == user.id,
            Feedback.message_id.in_(message_ids),
        )
    )
    return {
        message_id: rating
        for message_id, rating in rows
        if message_id is not None and rating is not None
    }
