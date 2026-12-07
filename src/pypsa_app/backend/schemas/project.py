"""Project request and response schemas"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.models import ProjectRole, RunStatus
from pypsa_app.backend.schemas.agent import AgentSessionSummary
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.common import ListMeta


class ProjectResponse(BaseModel):
    """Project API response.

    A project can have multiple owners under membership roles, so there is
    no ``user_id`` field. Ownership is expressed per caller as
    ``effective_role`` and ``via_admin``.
    """

    id: UUID
    name: str
    description: str | None = None
    # Set for a registered project, the user's own directory and its workdir.
    # Null for a provisioned one, whose workdir the app owns.
    path: str | None = None
    # Whether that directory is currently gone. Derived rather than stored, so
    # it answers for the tree as it is now.
    path_missing: bool = False
    workflow_url: str | None = None
    workflow_sha: str | None = None
    # The registry model the project is bound to, null for a general-only one.
    model_id: str | None = None
    # Whether a viewer role is open to every active user with no membership row.
    instance_visible: bool = False
    # Whether ``name`` is still the app-assigned placeholder.
    name_is_default: bool = False
    # The caller's own role on this project, and whether it came from the
    # admin capability rather than an explicit membership row.
    effective_role: ProjectRole
    via_admin: bool = False
    created_at: datetime
    updated_at: datetime


class ProjectCreate(BaseModel):
    """``name`` absent (or ``None``) assigns the next free "Untitled project N".

    ``model`` is a registry model id. Absent binds ``default_model``, an explicit
    null binds none (a general-only project).
    """

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    model: str | None = None


class ProjectUpdate(BaseModel):
    """Fields a project owner can update. Absent means untouched.

    An explicit null clears the description, which is why the route reads
    model_fields_set rather than testing for None.
    """

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    instance_visible: bool | None = None


class ProjectRunRef(BaseModel):
    id: UUID
    workflow: str
    configfile: str | None = None
    status: RunStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProjectReportRef(BaseModel):
    id: UUID
    name: str
    slug: str
    created_at: datetime
    updated_at: datetime
    network_paths: list[str]


class ProjectContentsResponse(BaseModel):
    """Everything a project holds, the blast radius a delete would take."""

    runs: list[ProjectRunRef]
    reports: list[ProjectReportRef]
    sessions: list[AgentSessionSummary]
    # Other members' chats are private yet go with the project, so only counted.
    other_session_count: int


class WorkdirEntryResponse(BaseModel):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None = None
    state: Literal["present", "remote", "filling"] = "present"
    source: str | None = None
    bytes_done: int | None = None
    bytes_total: int | None = None


class WorkdirListingResponse(BaseModel):
    """The immediate children of one workdir directory."""

    path: str
    entries: list[WorkdirEntryResponse]
    stale: bool = False
    run_id: str | None = None


class WorkdirRefreshRequest(BaseModel):
    """Re-index one source's mirror, or every source when `source` is null."""

    source: str | None = None


class WorkdirSourceResponse(BaseModel):
    """One source's manifest header: the last collect and the last refresh."""

    name: str
    run_id: str | None
    indexed_at: datetime
    refreshed_at: datetime | None = None


class WorkdirRefreshResponse(BaseModel):
    """The headers of the sources a refresh re-indexed."""

    sources: list[WorkdirSourceResponse]


class WorkflowCloneRequest(BaseModel):
    """Clone ``workflow`` at ``ref`` into a project's workdir.

    ``workflow`` accepts a registry model id or an http(s) git URL (unambiguous
    since a URL has a scheme). A falsy value (absent or empty) means the
    project's own model, or ``default_model`` for a project never cloned. An id
    clones its manifest's repository at the pinned ``ref`` unless ``ref``
    overrides it, a URL binds no model. Once cloned, the project's model is fixed
    and a different id or URL is a conflict.
    """

    workflow: str | None = None
    ref: str | None = None


class WorkflowStatusResponse(BaseModel):
    """A project's workflow clone status.

    `failed` carries the last clone's error, `branch` is null before `ready`.
    """

    status: Literal["absent", "cloning", "ready", "failed"]
    error: str | None = None
    workflow_url: str | None = None
    workflow_sha: str | None = None
    branch: str | None = None


class ProjectOpenFileRequest(BaseModel):
    """Open the network file at ``path`` as a new project. Synchronous, the
    file must be an existing `.nc`, `.h5` or `.xlsx`."""

    path: str = Field(min_length=1)


class ProjectRegisterRequest(BaseModel):
    """Adopt the checkout at ``path`` as a project. Synchronous, the
    directory must already be a git checkout."""

    path: str = Field(min_length=1)


class DirectoryEntry(BaseModel):
    """One child of a browsed directory, as the directory picker shows it."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    is_git_repo: bool = False


class DirectoryListingResponse(BaseModel):
    """The immediate children of one directory, plus the way back up."""

    path: str
    parent: str | None = None
    entries: list[DirectoryEntry]


class ProjectListMeta(ListMeta):
    """Pagination meta for the project list."""


class ProjectListResponse(BaseModel):
    data: list[ProjectResponse]
    meta: ProjectListMeta


class ProjectMemberResponse(BaseModel):
    """One user's role on a project, as the membership list shows it."""

    user: UserPublicResponse
    role: ProjectRole
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProjectMemberAdd(BaseModel):
    """Add an existing, already-known user to a project by id."""

    user_id: UUID
    role: ProjectRole = ProjectRole.VIEWER


class ProjectMemberRoleUpdate(BaseModel):
    """Change one member's role."""

    role: ProjectRole


class ProjectMemberListResponse(BaseModel):
    data: list[ProjectMemberResponse]


class MemberLookupResponse(BaseModel):
    """Users an owner's search box can offer to add."""

    data: list[UserPublicResponse]


class AdminProjectResponse(BaseModel):
    """A project row as the admin project list reports it.

    Unlike ``ProjectResponse``, ``instance_visible`` is the raw stored value,
    never masked by whether instance-wide visibility is currently enabled —
    an admin auditing projects needs to see what is actually on the row.
    Ownership and content are reported as counts plus the owner list, not the
    caller's own role, since this list has no "caller's role" to speak of.
    """

    id: UUID
    name: str
    instance_visible: bool
    owners: list[UserPublicResponse]
    member_count: int
    run_count: int
    report_count: int
    session_count: int
    created_at: datetime
    updated_at: datetime


class AdminProjectListResponse(BaseModel):
    data: list[AdminProjectResponse]
    meta: ListMeta
