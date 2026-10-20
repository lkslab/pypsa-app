"""Agent sessions, messages, runs, monitors, feedback and the model catalogue."""

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import false, func, text, true

from pypsa_app.backend.models.base import Base, str_enum, utcnow

if TYPE_CHECKING:
    from pypsa_app.backend.models.accounts import User
    from pypsa_app.backend.models.projects import Project
    from pypsa_app.backend.models.reports import Report


DEFAULT_SESSION_NAME = "New session"


class TitleSource(enum.StrEnum):
    """Who last set an ``AgentSession``'s name, stored as a native enum.

    DERIVED is the app's own naming (the default or the first message,
    truncated), GENERATED a model-written title, USER an explicit name that
    automatic titling never overwrites.
    """

    DERIVED = "derived"
    GENERATED = "generated"
    USER = "user"


class AgentSession(Base):
    """One assistant conversation. Messages are the content, this is the handle."""

    __tablename__ = "agent_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    owner: Mapped["User"] = relationship(foreign_keys=[user_id])

    # Every session lives in a project, so this cascades with it rather than
    # detaching. Sessions are otherwise private, only the owner ever reaches one.
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])

    name: Mapped[str] = mapped_column(String(255), default=DEFAULT_SESSION_NAME)
    title_source: Mapped[TitleSource] = mapped_column(
        str_enum(TitleSource, "title_source"),
        default=TitleSource.DERIVED,
        server_default=TitleSource.DERIVED.value,
        nullable=False,
    )
    # When a generated title was last written, null until one is.
    title_set_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # Null means the instance default model.
    model: Mapped[str | None] = mapped_column(String(255), default=None)
    # Extra instructions folded into the agent's dynamic system prompt for this session.
    instructions: Mapped[str | None] = mapped_column(Text, default=None)
    # Reassign, never mutate in place: a plain JSON column does not track mutation.
    skills: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # The subset of `skills` the user invoked directly. Reassign, never mutate in place.
    invoked_skills: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    # When a close-study last dropped the study skill. A turn that began before
    # it must not re-add the skill when it persists its own loads.
    study_closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # The session's own report, created lazily on first write. Deleting the
    # session leaves the report behind (a report is a project deliverable,
    # not scratch space that dies with its chat) since nothing cascades that
    # direction; SET NULL instead fires the other way, clearing this column
    # when the report itself is deleted.
    report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("reports.id", ondelete="SET NULL"),
        index=True,
        default=None,
    )
    report: Mapped["Report | None"] = relationship(foreign_keys=[report_id])

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )

    messages: Mapped[list["AgentMessage"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="AgentMessage.created_at",
    )
    # Named distinctly from the API's ``monitors`` (the armed, status-joined
    # shape in ``AgentSessionResponse``), so the two never collide under
    # ``from_attributes``, which would otherwise lazy-load every settled row
    # on every list instead of the real service query.
    monitor_rows: Mapped[list["AgentMonitor"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="AgentMonitor.created_at",
    )


class MessageStatus(enum.StrEnum):
    """An ``AgentMessage``'s status, stored as a plain string.

    QUEUED and STREAMING are the open statuses (``status.OPEN_STATUSES``). Every
    move off an open status goes through ``services/agent/status.py``.
    """

    COMPLETE = "complete"
    QUEUED = "queued"
    STREAMING = "streaming"
    ERROR = "error"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class AgentMessage(Base):
    """One chat message. A plain string for role, ``MessageStatus`` for status.

    Role is user, assistant, or event (a system-injected turn like a run resume).
    The schemas layer validates the role, which keeps the migration free of
    native enum types.
    """

    __tablename__ = "agent_messages"
    __table_args__ = (
        # At most one open row per session, so a concurrent turn open hits this index.
        Index(
            "uq_agent_messages_streaming",
            "session_id",
            unique=True,
            sqlite_where=text("status IN ('queued', 'streaming')"),
            postgresql_where=text("status IN ('queued', 'streaming')"),
        ),
        # At most one active reply per prompt, so a regenerate that flips the
        # old row off and the new one on can never leave two. Same dialect
        # split as `uq_agent_models_default`.
        Index(
            "uq_agent_messages_active_reply",
            "prompt_id",
            unique=True,
            sqlite_where=text("active = 1 AND prompt_id IS NOT NULL"),
            postgresql_where=text("active AND prompt_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"),
        index=True,
    )
    session: Mapped["AgentSession"] = relationship(back_populates="messages")

    role: Mapped[str] = mapped_column(String(16))
    # On an assistant row, the user or event row it answers. Regenerated
    # replies share one prompt_id. Prompt rows are only deleted with their
    # whole session.
    prompt_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="CASCADE"), index=True
    )
    # False on a superseded version of a regenerated reply; the thread, the
    # model's history and snapshots only see active rows.
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # Validated as AgentMessageParts at the API boundary, stored opaque.
    parts: Mapped[Any] = mapped_column(JSON, default=dict)
    status: Mapped[MessageStatus] = mapped_column(
        String(16), default=MessageStatus.COMPLETE
    )
    # Tree SHA snapshotting the workflow clone at the end of this turn.
    tree_sha: Mapped[str | None] = mapped_column(String(40))
    input_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    output_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    # The PydanticAI messages this turn produced, stored opaque and replayed as history.
    model_messages: Mapped[Any | None] = mapped_column(JSON, default=None)
    # Set on the turn that compacted the history: later turns start from this
    # summary plus that turn's own prompt and reply.
    compact_summary: Mapped[str | None] = mapped_column(Text, default=None)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, default=None)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    # Stamped when the row moves out of "streaming" into a terminal status.
    # Null for a row created already complete (created_at suffices there).
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # The seq of the last event folded into `parts`, the turn log holds the rest.
    parts_seq: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )


class AgentRun(Base):
    """One completed in-process subagent delegation within a turn's message.

    A delegation a cancelled turn left unfinished never gets a row.
    """

    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"),
        index=True,
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="CASCADE"),
        index=True,
    )
    agent: Mapped[str] = mapped_column(String(255))
    # The parent's tool-call id that opened this delegation.
    parent_call_id: Mapped[str | None] = mapped_column(String(255))
    # This delegation's own call id, as the agent's events name it.
    call_id: Mapped[str | None] = mapped_column(String(255))
    input: Mapped[Any] = mapped_column(JSON)
    output: Mapped[Any | None] = mapped_column(JSON, default=None)
    # "succeeded" or "failed"; plain string like the other agent statuses.
    status: Mapped[str] = mapped_column(String(9))
    error: Mapped[str | None] = mapped_column(Text)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMP)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)


class MonitorKind(enum.StrEnum):
    """What an ``AgentMonitor`` watches, a run's own flow-run id or a
    background task's."""

    RUN = "run"
    TASK = "task"


class MonitorState(enum.StrEnum):
    """An ``AgentMonitor``'s lifecycle state.

    ARMED is the only open state, FIRED, EXPIRED and CLEARED are all settled,
    distinguished by why the watch ended.
    """

    ARMED = "armed"
    FIRED = "fired"
    EXPIRED = "expired"
    CLEARED = "cleared"


class AgentMonitor(Base):
    """One armed watch over a run or task, owned by a chat session.

    Settling (fired, expired, cleared) stamps ``settled_at``, and a later turn that
    carries the outcome to the model stamps ``delivered_at`` and
    ``delivered_message_id``. A settled monitor without ``delivered_message_id`` is
    pending, a cleared one never is.
    """

    __tablename__ = "agent_monitors"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"),
        index=True,
    )
    session: Mapped["AgentSession"] = relationship(back_populates="monitor_rows")

    # The flow-run id being watched.
    subject_id: Mapped[uuid.UUID] = mapped_column(index=True)
    kind: Mapped[MonitorKind] = mapped_column(String(8))
    # Display name, e.g. a run's configfile or `workflow clone`.
    name: Mapped[str] = mapped_column(String(255))
    # What armed it, model-facing.
    message: Mapped[str] = mapped_column(Text)
    deadline: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    state: Mapped[MonitorState] = mapped_column(
        String(8), default=MonitorState.ARMED, nullable=False, index=True
    )
    outcome: Mapped[Any | None] = mapped_column(JSON)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # Set on an armed run monitor once its one early wake (a sibling FIRED
    # row) went out for the run's first failed job.
    early_fired_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    delivered_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # The resume turn's event message this monitor's outcome was carried
    # into. No FK, it would be circular between agent_monitors and
    # agent_messages in the squashed migration, so the delete cascade is
    # service-owned.
    delivered_message_id: Mapped[uuid.UUID | None] = mapped_column(
        index=True, default=None
    )
    # Instance ids carry no FK, so deletes can be in any order.
    claimed_by_instance_id: Mapped[uuid.UUID | None] = mapped_column(default=None)


class Feedback(Base):
    """One rating or report, plain string ``kind`` for the same reason as
    ``AgentMessage.role``.

    A rating (``kind="rating"``) carries ``message_id``, ``rating``, and a
    ``snapshot`` of the conversation at rating time. A report (``bug``,
    ``idea``, ``other``) carries neither ``rating`` nor ``snapshot``, and
    ``message_id`` is null. ``message_id`` also goes null for a rating whose
    message was later deleted, orphaning the row rather than the rating
    itself. The unique constraint caps one row per user per message, so a
    changed rating updates the existing row instead of inserting another.
    """

    __tablename__ = "feedback"
    __table_args__ = (
        UniqueConstraint("user_id", "message_id", name="uq_feedback_user_message"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16))
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="SET NULL"),
        index=True,
        default=None,
    )
    rating: Mapped[int | None] = mapped_column(Integer, default=None)
    tags: Mapped[Any] = mapped_column(JSON, default=list)
    comment: Mapped[str | None] = mapped_column(Text, default=None)
    context: Mapped[Any] = mapped_column(JSON, default=dict)
    snapshot: Mapped[Any | None] = mapped_column(JSON, default=None)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=utcnow,
        server_default=func.now(),
        nullable=False,
        index=True,
    )


class AgentModel(Base):
    """One curated, enabled assistant model, id is the provider's own model id.

    A disabled model has no row at all. Exactly one row is the default
    whenever the table is non-empty, enforced by the partial unique index
    below rather than in application code alone.
    """

    __tablename__ = "agent_models"
    __table_args__ = (
        # SQLite has no bare-boolean predicate and needs `is_default = 1`, while
        # Postgres accepts the bare column, hence two dialect-specific where clauses.
        Index(
            "uq_agent_models_default",
            "is_default",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default"),
        ),
    )

    id: Mapped[str] = mapped_column(String(512), primary_key=True)
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # The last probe of this id: "ok", "refused", or NULL when never probed.
    probe_status: Mapped[str | None] = mapped_column(String(16))
    probe_message: Mapped[str | None] = mapped_column(Text)
    probe_checked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
