"""Feedback service: rate/clear a message, submit a report, list and hydrate.

The only module writing `Feedback` rows. A rating upserts on `(user_id,
message_id)` and carries a capped conversation snapshot. A report carries
neither a message nor a snapshot.
"""

import json
from typing import Any, Literal, get_args
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.filters import FieldMap, FieldSpec, apply_filter_to_query
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Feedback,
    MessageStatus,
    User,
)
from pypsa_app.backend.pagination import apply_pagination, list_meta
from pypsa_app.backend.schemas.feedback import (
    FeedbackAdminResponse,
    FeedbackCreate,
    FeedbackFilterParams,
    FeedbackKind,
    FeedbackListResponse,
    FeedbackResponse,
    RatingRequest,
)
from pypsa_app.backend.services.agent.versions import active_messages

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
    """Recursively cut every `str` leaf over `PART_STRING_MAX`, marked with a
    trailing `…`."""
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
    """Build a rating's conversation snapshot, trimmed to `SNAPSHOT_MAX_BYTES`
    from the oldest message but never dropping the rated message itself.

    Superseded versions are left out; `session.messages` is already ordered by
    `created_at` (the relationship's own `order_by`). Each message is
    JSON-encoded once; the running total is then adjusted by the popped
    message's own byte length instead of re-encoding the whole payload per
    drop, so trimming a long conversation is linear instead of quadratic.
    """
    thread = active_messages(session)
    cutoff = next(i for i, m in enumerate(thread) if m.id == upto.id)
    kept = thread[: cutoff + 1]

    messages = [
        {"role": m.role, "status": m.status, "parts": _truncate_parts(m.parts)}
        for m in kept
    ]
    lengths = [len(json.dumps(m).encode()) for m in messages]

    # The envelope's own bytes with an empty messages list, so the running
    # total below only has to add each message's own encoded length plus the
    # ", " separators the array's json.dumps rendering puts between items.
    envelope_size = len(
        json.dumps({"version": 1, "model": session.model, "messages": []}).encode()
    )
    total = envelope_size + sum(lengths) + 2 * (len(lengths) - 1)

    while len(messages) > 1 and total > SNAPSHOT_MAX_BYTES:
        total -= lengths.pop(0) + 2
        messages.pop(0)

    return {"version": 1, "model": session.model, "messages": messages}


def _own_rating(db: Session, user: User, message_id: UUID) -> Feedback | None:
    return db.scalar(
        select(Feedback).where(
            Feedback.user_id == user.id, Feedback.message_id == message_id
        )
    )


def rate_message(
    db: Session, user: User, session_id: UUID, message_id: UUID, body: RatingRequest
) -> Feedback:
    """Upsert a rating on a complete assistant message, snapshotting the
    conversation at rating time.

    Two concurrent first ratings on the same message both see no row and
    race to insert; the loser's flush trips `uq_feedback_user_message`,
    caught here to fall back onto the update path against the row the winner
    just committed, same pattern as `services/users.py`'s `create_user`.
    """
    session = _own_session(db, user, session_id)
    message = db.get(AgentMessage, message_id)
    if message is None or message.session_id != session.id:
        raise FeedbackError(404, "Message not found")
    if message.role != "assistant" or message.status != MessageStatus.COMPLETE:
        raise FeedbackError(422, "Only a complete assistant message can be rated")
    if not message.active:
        raise FeedbackError(422, "A replaced version can no longer be rated")

    snapshot = build_snapshot(session, message)

    row = _own_rating(db, user, message_id)
    if row is None:
        row = Feedback(user_id=user.id, kind="rating", message_id=message_id)
        db.add(row)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            row = _own_rating(db, user, message_id)
            if row is None:
                msg = "Rating row vanished after a unique-constraint race"
                raise RuntimeError(msg) from None

    row.rating = body.rating
    row.tags = list(body.tags)
    row.comment = body.comment
    row.snapshot = snapshot

    db.commit()
    db.refresh(row)
    return row


def clear_rating(db: Session, user: User, session_id: UUID, message_id: UUID) -> None:
    """Delete the caller's rating on a message. 404 if the message doesn't
    exist or isn't in this session, the same check `rate_message` makes;
    once past that, DELETE stays 204 whether or not a rating row exists."""
    session = _own_session(db, user, session_id)
    message = db.get(AgentMessage, message_id)
    if message is None or message.session_id != session.id:
        raise FeedbackError(404, "Message not found")

    row = _own_rating(db, user, message_id)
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
    db: Session, filters: FeedbackFilterParams
) -> FeedbackListResponse:
    """Paginated feedback rows joined with the owner's username, newest first
    by default. `filters.after` restricts to rows created since a given time."""
    query = select(Feedback, User.username).join(User, Feedback.user_id == User.id)
    query = apply_filter_to_query(query, filters.filter_q, _FEEDBACK_FIELD_MAP)
    if filters.after is not None:
        query = query.where(Feedback.created_at > filters.after)

    paged_query, total = apply_pagination(
        query,
        Feedback,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "kind", "rating"},
    )
    rows = list(db.execute(paged_query))

    data = [
        FeedbackAdminResponse(
            **FeedbackResponse.model_validate(feedback).model_dump(),
            username=username,
            snapshot=feedback.snapshot,
        )
        for feedback, username in rows
    ]
    return FeedbackListResponse(data=data, meta=list_meta(total, filters, len(rows)))


def ratings_for_session(
    db: Session, user: User, session_id: UUID
) -> dict[UUID, Literal[1, -1]]:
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
        if message_id is not None and rating in (1, -1)
    }
