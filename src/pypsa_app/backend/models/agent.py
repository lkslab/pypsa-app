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


DEFAULT_SESSION_NAME = "New session"


class TitleSource(enum.StrEnum):
    """Who last set an ``AgentSession``'s name, stored as a string.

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

    # Cascades with the project, sessions are private to their owner.
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])

    # Set on a fork: the session and message it branched from. The links
    # survive the parent's deletion as null.
    parent_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="SET NULL"), index=True, default=None
    )
    parent_message_id: Mapped[uuid.UUID | None] = mapped_column(
        # use_alter: messages and sessions point at each other, so Postgres
        # needs this constraint added after both tables exist.
        ForeignKey(
            "agent_messages.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_agent_sessions_parent_message_id",
        ),
        default=None,
    )

    name: Mapped[str] = mapped_column(String(255), default=DEFAULT_SESSION_NAME)
    title_source: Mapped[TitleSource] = mapped_column(
        str_enum(TitleSource),
        default=TitleSource.DERIVED,
        server_default=TitleSource.DERIVED.value,
        nullable=False,
    )
    # When a generated title was last written, null until one is.
    title_set_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # Null means the instance default model.
    model: Mapped[str | None] = mapped_column(String(255), default=None)
    # Reassign, never mutate in place: a plain JSON column does not track mutation.
    skills: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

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
        foreign_keys="AgentMessage.session_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentMessage.created_at",
    )
    # Not `monitors`, the API shape's name, which ``from_attributes`` would lazy-load.
    monitor_rows: Mapped[list["AgentMonitor"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentMonitor.created_at",
    )


class MessageStatus(enum.StrEnum):
    """An ``AgentMessage``'s status, stored as a string.

    QUEUED and STREAMING are the open statuses (``OPEN_STATUSES``). Every
    move off an open status goes through ``services/agent/status.py``.
    """

    COMPLETE = "complete"
    QUEUED = "queued"
    STREAMING = "streaming"
    ERROR = "error"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


OPEN_STATUSES = frozenset({MessageStatus.QUEUED, MessageStatus.STREAMING})
"""A row in one of these is not settled: queued waits for the worker, streaming runs."""


class AgentMessage(Base):
    """One chat message. A plain string for role, ``MessageStatus`` for status.

    Role is user, assistant, or event (a system-injected turn like a run resume).
    The schemas layer validates the role.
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
        # At most one active reply per prompt, as `uq_agent_models_default` per dialect.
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
    session: Mapped["AgentSession"] = relationship(
        back_populates="messages", foreign_keys=[session_id]
    )

    role: Mapped[str] = mapped_column(String(16))
    # On an assistant row, the prompt row it answers. Regenerated replies share one.
    prompt_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="CASCADE"), index=True
    )
    # False on a superseded regenerated reply, which the thread and history skip.
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # Validated as AgentMessageParts at the API boundary, stored opaque.
    parts: Mapped[Any] = mapped_column(JSON, default=dict)
    # On a user row, the `MessageContext` it was sent with, as dumped JSON.
    context: Mapped[Any | None] = mapped_column(JSON, default=None)
    status: Mapped[MessageStatus] = mapped_column(
        str_enum(MessageStatus), default=MessageStatus.COMPLETE
    )
    # Tree SHA snapshotting the workflow clone at the end of this turn.
    tree_sha: Mapped[str | None] = mapped_column(String(40))
    input_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    output_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    # The PydanticAI messages this turn produced, stored opaque and replayed as history.
    model_messages: Mapped[Any | None] = mapped_column(JSON, default=None)
    # Set on the turn that compacted history, later turns start from this summary.
    compact_summary: Mapped[str | None] = mapped_column(Text, default=None)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, default=None)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    # Stamped on leaving "streaming", null for a row created complete.
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # The session log id of the last live frame folded into `parts`, the log
    # holds the rest. "0-0" sorts before every id the log assigns.
    parts_seq: Mapped[str] = mapped_column(
        String(32), default="0-0", server_default="0-0", nullable=False
    )
    # A `MessageFailure` dump, set at settle on a reply that failed.
    failure: Mapped[Any | None] = mapped_column(JSON, default=None)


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
    # "succeeded" or "failed".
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
    """What an ``AgentMonitor`` watches, a run or a project's workflow clone."""

    RUN = "run"
    CLONE = "clone"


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
    """One armed watch over a run or workflow clone, owned by a chat session.

    A monitor wakes the model twice at most. The early wake goes out for the
    run's first failed job and stamps ``early_fired_at`` and
    ``early_delivered_message_id``. The settled wake follows once the monitor
    settles (fired, expired, cleared), which stamps ``settled_at``, and a message
    carrying the outcome stamps ``delivered_message_id``. A settled monitor without
    ``delivered_message_id`` is pending, a cleared one never is.
    """

    __tablename__ = "agent_monitors"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"),
        index=True,
    )
    session: Mapped["AgentSession"] = relationship(back_populates="monitor_rows")

    subject_id: Mapped[uuid.UUID] = mapped_column(index=True)
    kind: Mapped[MonitorKind] = mapped_column(str_enum(MonitorKind))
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
    # Set once the monitor's one early wake went out for the run's first failed job.
    early_fired_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # The resume event message carrying this outcome. No FK, it would be circular
    # with agent_messages in the squashed migration, so the service cascades.
    delivered_message_id: Mapped[uuid.UUID | None] = mapped_column(
        index=True, default=None
    )
    # The event message carrying the early wake, no FK for the same reason.
    early_delivered_message_id: Mapped[uuid.UUID | None] = mapped_column(
        index=True, default=None
    )


class Feedback(Base):
    """One rating or report, with a plain string ``kind`` like ``AgentMessage.role``.

    Only a rating carries ``rating`` and ``snapshot``, and ``message_id`` goes null
    when its message is deleted. One row per user per message.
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
        # SQLite needs `is_default = 1`, Postgres the bare column, so two where clauses.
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


class AgentCatalogueState(Base):
    """Cache state of the model catalogue, a single row with `id` 1.

    Holds the bootstrap probe's refusal while no default model exists.
    """

    __tablename__ = "agent_catalogue_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    bootstrap_refusal_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    bootstrap_refusal_checked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, nullable=True
    )
