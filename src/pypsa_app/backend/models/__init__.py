"""SQLAlchemy tables, their enums and the declarative base, one module per domain."""

from pypsa_app.backend.models.accounts import (
    FederatedIdentity,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.models.agent import (
    DEFAULT_SESSION_NAME,
    OPEN_STATUSES,
    AgentCatalogueState,
    AgentMessage,
    AgentModel,
    AgentMonitor,
    AgentRun,
    AgentSession,
    Feedback,
    MessageStatus,
    MonitorKind,
    MonitorState,
    TitleSource,
)
from pypsa_app.backend.models.base import Base, str_enum, utcnow
from pypsa_app.backend.models.boards import BoardEntry, EntryOrigin
from pypsa_app.backend.models.infra import (
    Instance,
    Job,
    RuntimeSetting,
)
from pypsa_app.backend.models.metering import LedgerEntry, LedgerKind, Meter
from pypsa_app.backend.models.networks import (
    NetworkSourceVerdict,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.models.projects import (
    OPEN_FILL_STATUSES,
    FileFill,
    FillStatus,
    Project,
    ProjectMember,
    ProjectRole,
)
from pypsa_app.backend.models.reports import (
    Report,
)
from pypsa_app.backend.models.runs import (
    BackendType,
    ComputeBackendRow,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    backend_allowlist,
)
from pypsa_app.backend.models.store import (
    SnapshotCause,
    StoreName,
    StoreNamespace,
    StorePointer,
    StorePublishRequest,
    StoreSnapshot,
    StoreTier,
)
from pypsa_app.backend.models.study import Study, StudyRun
from pypsa_app.backend.models.wallets import HolderKind, Wallet

__all__ = [
    "DEFAULT_SESSION_NAME",
    "OPEN_FILL_STATUSES",
    "OPEN_STATUSES",
    "AgentCatalogueState",
    "AgentMessage",
    "AgentModel",
    "AgentMonitor",
    "AgentRun",
    "AgentSession",
    "BackendType",
    "Base",
    "BoardEntry",
    "ComputeBackendRow",
    "EntryOrigin",
    "FederatedIdentity",
    "Feedback",
    "FileFill",
    "FillStatus",
    "HolderKind",
    "Instance",
    "Job",
    "LedgerEntry",
    "LedgerKind",
    "MessageStatus",
    "Meter",
    "MonitorKind",
    "MonitorState",
    "NetworkSourceVerdict",
    "Project",
    "ProjectMember",
    "ProjectRole",
    "Report",
    "Run",
    "RunJob",
    "RunJobCache",
    "RunJobCauseClass",
    "RunJobStatus",
    "RunStatus",
    "RuntimeSetting",
    "SnapshotCause",
    "SourceOrigin",
    "StoreName",
    "StoreNamespace",
    "StorePointer",
    "StorePublishRequest",
    "StoreSnapshot",
    "StoreTier",
    "Study",
    "StudyRun",
    "TitleSource",
    "User",
    "UserRole",
    "UserStatus",
    "VerdictKind",
    "Wallet",
    "backend_allowlist",
    "str_enum",
    "utcnow",
]
