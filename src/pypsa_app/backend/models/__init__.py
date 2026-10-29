"""SQLAlchemy tables, their enums and the declarative base, one module per domain."""

from pypsa_app.backend.models.accounts import (
    FederatedIdentity,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.models.agent import (
    DEFAULT_SESSION_NAME,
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
from pypsa_app.backend.models.infra import (
    Instance,
    Job,
    RuntimeSetting,
    Task,
    TaskKind,
    TaskStatus,
)
from pypsa_app.backend.models.networks import (
    NetworkSourceVerdict,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.models.projects import (
    Project,
    ProjectMember,
    ProjectRole,
)
from pypsa_app.backend.models.reports import (
    Report,
    ReportCellRun,
    ReportRunStatus,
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
from pypsa_app.backend.models.study import Study, StudyRun

__all__ = [
    "DEFAULT_SESSION_NAME",
    "AgentMessage",
    "AgentModel",
    "AgentMonitor",
    "AgentRun",
    "AgentSession",
    "BackendType",
    "Base",
    "ComputeBackendRow",
    "FederatedIdentity",
    "Feedback",
    "Instance",
    "Job",
    "MessageStatus",
    "MonitorKind",
    "MonitorState",
    "NetworkSourceVerdict",
    "Project",
    "ProjectMember",
    "ProjectRole",
    "Report",
    "ReportCellRun",
    "ReportRunStatus",
    "Run",
    "RunJob",
    "RunJobCache",
    "RunJobCauseClass",
    "RunJobStatus",
    "RunStatus",
    "RuntimeSetting",
    "SourceOrigin",
    "Study",
    "StudyRun",
    "Task",
    "TaskKind",
    "TaskStatus",
    "TitleSource",
    "User",
    "UserRole",
    "UserStatus",
    "VerdictKind",
    "backend_allowlist",
    "str_enum",
    "utcnow",
]
