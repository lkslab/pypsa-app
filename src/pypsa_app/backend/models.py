"""SQLAlchemy database models"""

import enum
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    Boolean,
    Column,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import (
    Mapped,
    column_property,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import false, func, text, true

from pypsa_app.backend.database import Base


def utcnow() -> datetime:
    """Naive UTC, matching the TIMESTAMP WITHOUT TIME ZONE columns.

    Stamped in Python rather than by the server, because a report's updated_at is
    its optimistic-concurrency token and SQLite's CURRENT_TIMESTAMP only has
    second resolution — two saves in the same second would look like one. Also
    Prefect's server import recompiles SQLite's ``func.now()`` with
    literal-execute binds, which a multi-row flush cannot carry.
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


backend_allowlist = Table(
    "backend_allowlist",
    Base.metadata,
    Column(
        "user_id",
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "backend_id",
        Uuid,
        ForeignKey("compute_backends.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class BackendType(enum.StrEnum):
    """A compute backend's dispatch kind, deciding which adapter runs it.

    LOCAL is the single in-process sentinel row, running the worker's own
    `EXEC_RUNTIME`. SLURM_SSH is a cluster reached over SSH, declared in the
    backends file.
    """

    LOCAL = "local"
    SLURM_SSH = "slurm-ssh"


class ComputeBackendRow(Base):
    """A registered compute backend (`local` or `slurm-ssh`).

    A backend with no ``allowlist_users`` rows is open to every active
    member; one or more rows restrict it to admins plus the listed users
    (see ``services/runs/access.get_user_backends``).
    """

    __tablename__ = "compute_backends"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    # Dispatch kind. Plain varchar rather than a native DB enum so adding a
    # BackendType member needs no type migration. The vocabulary itself is
    # BackendType, which sync_backends coerces every spec through.
    type: Mapped[BackendType] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(default=True)
    # The backends file's `default: true`, the one a nameless run lands on.
    is_default: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )
    # Stamped in Python: Prefect compiles SQLite's now() with literal_execute
    # params, which breaks the ORM's batched executemany UPDATE of two rows.
    updated_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now(), onupdate=utcnow
    )

    allowlist_users: Mapped[list["User"]] = relationship(secondary=backend_allowlist)

    @property
    def allowlist_user_ids(self) -> list[uuid.UUID]:
        return [u.id for u in self.allowlist_users]


class UserRole(enum.StrEnum):
    """A user's instance-wide admin role, distinct from account status.

    A disabled admin still carries the ADMIN role, it just cannot sign in.
    """

    ADMIN = "admin"
    MEMBER = "member"


class UserStatus(enum.StrEnum):
    """A user account's lifecycle state, independent of its role."""

    PENDING = "pending"
    ACTIVE = "active"
    DISABLED = "disabled"


class Permission(enum.StrEnum):
    """The instance-admin capabilities, named resource:action.

    Project-level authorization is a separate, project-scoped concern layered
    on top of these.
    """

    USERS_MANAGE = "users:manage"
    BACKENDS_MANAGE = "backends:manage"
    SYSTEM_MANAGE = "system:manage"
    PROJECTS_MANAGE_ALL = "projects:manage_all"


class ProjectRole(enum.StrEnum):
    """A user's project-scoped role, gating what they may do within it.

    Ranked viewer < editor < owner, always resolved per user and project
    rather than read off a row directly.
    """

    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


class User(Base):
    __tablename__ = "users"

    # Primary key
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    # User profile
    username: Mapped[str] = mapped_column(String(255), unique=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512))

    # Argon2id hash for internal accounts. Null for the system user.
    password_hash: Mapped[str | None] = mapped_column(String(255))

    # Timestamps
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )
    last_login: Mapped[datetime | None] = mapped_column(TIMESTAMP)

    # Role is used for permissions
    role: Mapped[UserRole] = mapped_column(
        str_enum(UserRole, "user_role"),
        default=UserRole.MEMBER,
        nullable=False,
        index=True,
    )
    # Account lifecycle, independent of role. Gates sign-in, not what an
    # active user is allowed to do.
    status: Mapped[UserStatus] = mapped_column(
        str_enum(UserStatus, "user_status"),
        default=UserStatus.PENDING,
        nullable=False,
        index=True,
    )

    def update_last_login(self) -> None:
        """Update last login timestamp to current time"""
        self.last_login = datetime.now(UTC)


class Project(Base):
    """A container grouping networks, runs, sessions and reports under one owner."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)

    # Null means provisioned, with the workdir under projects_path/{id}.
    # Unique, so a directory can't be registered twice.
    path: Mapped[str | None] = mapped_column(Text, unique=True)

    # Git URL the project's runs execute from, read from origin/HEAD when the
    # checkout lands or at registration.
    workflow_url: Mapped[str | None] = mapped_column(Text)

    # Immutable ground-truth commit the diff story measures against, read
    # from origin/HEAD when the checkout lands or at registration.
    workflow_sha: Mapped[str | None] = mapped_column(String(40))

    # When true, every active user without a membership row gets implicit
    # VIEWER access.
    instance_visible: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False, index=True
    )
    # True while `name` is still the app-assigned placeholder, cleared once a
    # user rename or the auto-naming turn writes one.
    name_is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )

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

    members: Mapped[list["ProjectMember"]] = relationship(cascade="all, delete-orphan")


class ProjectMember(Base):
    """One user's explicit role on a project. Composite PK, no surrogate id.

    Always resolved through ``policy.effective_role`` rather than read
    directly, a membership row is only one input among several.
    """

    __tablename__ = "project_members"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[ProjectRole] = mapped_column(
        str_enum(ProjectRole, "project_role"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )

    user: Mapped["User"] = relationship(foreign_keys=[user_id])


class Report(Base):
    """A document's metadata. The markdown body lives in a workdir file.

    Its own table rather than a blob on the network: a report is a project-level
    artifact, and ``updated_at`` doubles as the save endpoint's concurrency token.
    """

    __tablename__ = "reports"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])

    name: Mapped[str] = mapped_column(String(255))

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


class ReportRunStatus(enum.StrEnum):
    """A report cell run's lifecycle, stored as a native enum."""

    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    TIMEOUT = "timeout"
    STOPPED = "stopped"
    SUPERSEDED = "superseded"


class ReportCellRun(Base):
    """One run of a report's python cells, executed by a detached agent job."""

    __tablename__ = "report_runs"
    __table_args__ = (
        # At most one running row per report, so two starts can never both win.
        Index(
            "uq_report_runs_one_running",
            "report_id",
            unique=True,
            sqlite_where=text("status = 'running'"),
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), index=True, nullable=False
    )
    status: Mapped[ReportRunStatus] = mapped_column(
        str_enum(ReportRunStatus, "report_run_status"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(String(500))
    total: Mapped[int] = mapped_column(nullable=False)
    cell_index: Mapped[int] = mapped_column(default=0, nullable=False)
    # The cell the driver last reported starting, None during boot and setup.
    current: Mapped[int | None] = mapped_column()
    acked_seq: Mapped[int] = mapped_column(
        default=0, server_default="0", nullable=False
    )
    heartbeat_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)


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

    STREAMING is the only open status. Every move off it goes through
    ``services/agent/status.py``. INTERRUPTED is a turn stranded mid-stream by
    a stopped instance, settled by the reaper.
    """

    COMPLETE = "complete"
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
        # At most one streaming row per session, so a second turn opening (or
        # resume delivery) while one streams hits this instead of a Python
        # scan. Same dialect split as `uq_agent_models_default`.
        Index(
            "uq_agent_messages_streaming",
            "session_id",
            unique=True,
            sqlite_where=text("status = 'streaming'"),
            postgresql_where=text("status = 'streaming'"),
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
    # Bumped by every push from the agent. A streaming row whose heartbeat goes
    # stale is the reaper's to interrupt. Null on a row that never streamed.
    heartbeat_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)
    # Set by Stop, so the next push ack tells the agent to cancel.
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # The highest seq the api took from the agent, so a resend is idempotent.
    acked_seq: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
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
    """One armed watch over a run or Prefect task, owned by a chat session.

    Evaluated by the reconcile tick rather than a dedicated polling loop.
    Settling (fired/expired/cleared) stamps ``settled_at``, and a later turn
    that actually carries the outcome to the model stamps ``delivered_at``
    plus ``delivered_message_id`` (that turn's event message). A monitor is
    "pending" while settled (fired or expired) but ``delivered_message_id``
    is still null -- cleared monitors are never pending.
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


class RunStatus(enum.StrEnum):
    """Coarse run status, shared by every execution backend.

    The backend's job state and Prefect's StateType each collapse onto these
    six members through the mapping tables in ``services/runs/status.py``,
    rather than the app tracking either vocabulary's finer-grained states.
    """

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    CRASHED = "CRASHED"


class RunJobStatus(enum.StrEnum):
    """Coarse status of one Snakemake job within a run."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class RunJobCache(enum.StrEnum):
    """Whether a completed job reused or populated Snakemake's job cache."""

    HIT = "HIT"
    STORED = "STORED"


class RunJobCauseClass(enum.StrEnum):
    """Why a job failed, as filed by the hub's rules or the diagnostician."""

    CONFIG = "config"
    INPUT_DATA = "input-data"
    SOLVER = "solver"
    RESOURCE_KILL = "resource-kill"
    EXTERNAL_TRANSIENT = "external-transient"
    SCHEDULER_INFRA = "scheduler-infra"
    UNKNOWN = "unknown"


class RunJob(Base):
    """One Snakemake job within a run, projected from the backend's event stream.

    Rows are keyed by ``(run_id, snakemake_job_id)`` and written only by
    ``services/runs/record.py``'s ``apply_events``, which upserts them as the
    run's event stream is tailed rather than the backend or plugin writing
    them directly.
    """

    __tablename__ = "run_jobs"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "snakemake_job_id", name="uq_run_jobs_run_snakemake_job"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"),
        index=True,
    )
    snakemake_job_id: Mapped[int] = mapped_column(Integer)
    rule: Mapped[str] = mapped_column(String(255), index=True)
    wildcards: Mapped[Any | None] = mapped_column(JSON)
    resources: Mapped[Any | None] = mapped_column(JSON)
    threads: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[RunJobStatus] = mapped_column(
        str_enum(RunJobStatus, "run_job_status"),
        default=RunJobStatus.QUEUED,
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    shellcmd: Mapped[str | None] = mapped_column(Text)
    log_path: Mapped[str | None] = mapped_column(Text)
    benchmark_path: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    traceback: Mapped[str | None] = mapped_column(Text)
    wall_seconds: Mapped[float | None] = mapped_column(Float)
    max_rss_mb: Mapped[float | None] = mapped_column(Float)
    cpu_seconds: Mapped[float | None] = mapped_column(Float)
    io_in_mb: Mapped[float | None] = mapped_column(Float)
    io_out_mb: Mapped[float | None] = mapped_column(Float)
    cache: Mapped[RunJobCache | None] = mapped_column(
        str_enum(RunJobCache, "run_job_cache"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduler_job_id: Mapped[str | None] = mapped_column(String(64))
    cause_class: Mapped[RunJobCauseClass | None] = mapped_column(
        str_enum(RunJobCauseClass, "run_job_cause_class"), nullable=True
    )
    cause: Mapped[str | None] = mapped_column(Text)


class Run(Base):
    """Persists run metadata for statistics.

    Job metadata is projected from the backend's event stream onto
    ``run_jobs`` rows (``services/runs/record.py``) and survives after the
    backend itself garbage collects the job.
    """

    __tablename__ = "runs"

    # The app's own identity for the run, used in URLs and callback payloads.
    # Also the id of the Prefect flow run executing it (tasks/run_flow.py):
    # one flow run is one run, local or HPC, so the row and its flow run
    # always share an id rather than the row tracking one separately.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    backend_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compute_backends.id", ondelete="SET NULL"),
        index=True,
    )
    backend: Mapped["ComputeBackendRow | None"] = relationship(
        foreign_keys=[backend_id]
    )
    # Every run lives in a project, so this cascades with it rather than
    # detaching.
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])
    # Set when an agent turn created the run, so the run links back to its chat.
    agent_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="SET NULL"),
        index=True,
    )
    agent_session: Mapped["AgentSession | None"] = relationship(
        foreign_keys=[agent_session_id]
    )
    # A plain study run, or a bundle's run onto its folded config (see RunKind).
    kind: Mapped[str] = mapped_column(
        String(16), default="study", server_default="study", nullable=False, index=True
    )
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )

    # Job creation inputs (set once at creation, never synced)
    workflow: Mapped[str] = mapped_column(Text)
    configfile: Mapped[str | None] = mapped_column(String(512))
    snakemake_args: Mapped[Any | None] = mapped_column(JSON)
    # rsync filter patterns, workdir-relative. None pulls everything the
    # backend allows. Meaningful only to a backend that pulls outputs back to
    # the hub on collect (see services/runs/compute). No-op elsewhere.
    pull: Mapped[Any | None] = mapped_column(JSON)
    # The `keep` patterns of the workflow's pypsa-app.yaml, workdir-relative.
    keep: Mapped[Any | None] = mapped_column(JSON)
    # The config file this run launched with. Deferred so list queries never
    # ship the text, and paired with a SQL-computed presence flag.
    config_snapshot: Mapped[str | None] = mapped_column(Text, deferred=True)
    has_config_snapshot: Mapped[bool] = column_property(config_snapshot.isnot(None))

    callback_url: Mapped[str | None] = mapped_column(String(512))

    # Job metadata (synced from the backend)
    git_sha: Mapped[str | None] = mapped_column(String(40))
    # Whether the checked-out workflow tree had uncommitted changes at run time.
    git_dirty: Mapped[bool | None] = mapped_column(Boolean)
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"),
        default=RunStatus.QUEUED,
        nullable=False,
    )
    exit_code: Mapped[int | None] = mapped_column(Integer)
    # Client-facing explanation set only when a forced terminal fires, never
    # for a run that ends through its own natural report.
    status_reason: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # Bumped by the executing flow while it is alive (both wrapper flows); the
    # reconcile poller's own signal that a RUNNING row's worker is still there,
    # distinct from Prefect's own state which a SIGKILLed worker never updates.
    heartbeat_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # Set while a flow (either wrapper) holds the run's project-lock and VM-slot
    # leases, cleared once they are released. Lets a dead flow's leases be
    # renewed, then released, by id instead of by the flow that acquired them.
    concurrency_lease_id: Mapped[uuid.UUID | None] = mapped_column()
    total_job_count: Mapped[int | None] = mapped_column(Integer)
    jobs_finished: Mapped[int | None] = mapped_column(Integer)
    # The workflow's DAG, projected from the backend's `rulegraph` event.
    rulegraph: Mapped[Any | None] = mapped_column(JSON)
    # The workflow-level failure message (a `error` event's `exception` or
    # `message`), distinct from a single job's own `error_message`.
    error: Mapped[str | None] = mapped_column(Text)
    # Workdir-relative paths `collect` found already newer at the hub and left
    # alone (hub-wins). Null until a collect has run, empty once one has and
    # found nothing to skip.
    skipped_paths: Mapped[Any | None] = mapped_column(JSON)
    # True when a job-reported terminal run parsed no events, null until decided.
    telemetry_missing: Mapped[bool | None] = mapped_column(Boolean)
    # Lease the reconcile pass claims the row with: due once NULL or past.
    next_check_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, index=True)

    jobs: Mapped[list["RunJob"]] = relationship(
        cascade="all, delete-orphan", order_by="RunJob.snakemake_job_id"
    )


class Instance(Base):
    """One running api process, alive while its heartbeat is fresh.

    Rows owned by an instance carry its id without a foreign key, so the reaper
    deletes instances and the rows they owned in either order.
    """

    __tablename__ = "instances"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    hostname: Mapped[str] = mapped_column(String(255))
    pid: Mapped[int] = mapped_column(Integer)
    # Job kinds served, comma-padded (",run,task,") so LIKE ',<kind>,' is exact.
    kinds: Mapped[str] = mapped_column(
        String(64), default=",", server_default=",", nullable=False
    )


JobKind = Literal["run", "task"]
JOB_KINDS: tuple[JobKind, ...] = ("run", "task")


class Job(Base):
    """One unit of work for the worker, claimed through a lease.

    Status-less: the business row (run, task) keeps the domain status. Lease,
    heartbeat, cancel flag, attempts and done_at are written only by
    ``backend.jobs`` and ``claims.claim_job``.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "kind", "done_at", "lease_until"),
        # One held row per group, so two claimers can never both win a group.
        Index(
            "uq_jobs_group_held",
            "group_key",
            unique=True,
            sqlite_where=text("claimed_by IS NOT NULL AND done_at IS NULL"),
            postgresql_where=text("claimed_by IS NOT NULL AND done_at IS NULL"),
        ),
        Index(
            "uq_jobs_ref_open",
            "kind",
            "ref_id",
            unique=True,
            sqlite_where=text("done_at IS NULL"),
            postgresql_where=text("done_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    group_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    # No foreign key: the reaper deletes instances and their jobs in either order.
    claimed_by: Mapped[uuid.UUID | None] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    heartbeat_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    done_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)


TaskKind = Literal["clone", "upload", "upload_url", "convert"]


class TaskStatus(enum.StrEnum):
    """A short task's lifecycle, stored as a native enum."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Task(Base):
    """A short background task (clone, upload, convert) and its outcome."""

    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[TaskStatus] = mapped_column(
        str_enum(TaskStatus, "task_status"),
        default=TaskStatus.QUEUED,
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)


class TaskOwner(Base):
    """Who queued a background task, so its result is only served back to them.

    Prefect's flow-run record holds no app identity, so this is the only record
    of it. Rows are pruned past the result TTL, after which the task_id is
    meaningless.
    """

    __tablename__ = "task_owners"

    task_id: Mapped[str] = mapped_column(String(155), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    label: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, server_default=func.now(), nullable=False, index=True
    )


class RuntimeSetting(Base):
    """Generic key-value store for settings a local user edits from the UI.

    Server mode keeps these env-only, so the table only fills in local mode.
    """

    __tablename__ = "runtime_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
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


class FederatedIdentity(Base):
    """Maps one OIDC provider identity to a user.

    Exact match on (issuer, subject).
    """

    __tablename__ = "federated_identities"
    __table_args__ = (
        UniqueConstraint(
            "issuer", "subject", name="uq_federated_identity_issuer_subject"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    issuer: Mapped[str] = mapped_column(String(512))
    subject: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )
    last_login: Mapped[datetime | None] = mapped_column(TIMESTAMP)
