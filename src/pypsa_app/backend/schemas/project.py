"""Project request and response schemas"""

from datetime import datetime
from pathlib import Path
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.models import ProjectRole, RunStatus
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
    workflow_ref: str | None = None
    # Whether a viewer role is open to every active user with no membership row.
    instance_visible: bool = False
    is_personal: bool = False
    # The caller's own role on this project, and whether it came from the
    # admin capability rather than an explicit membership row.
    effective_role: ProjectRole
    via_admin: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _flag_a_vanished_directory(self) -> Self:
        if self.path is not None and not Path(self.path).is_dir():
            self.path_missing = True
        return self


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None


class ProjectUpdate(BaseModel):
    """Fields a project owner can update. Absent means untouched.

    An explicit null clears the description, which is why the route reads
    model_fields_set rather than testing for None.
    """

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    instance_visible: bool | None = None


class ProjectNetworkRef(BaseModel):
    id: UUID
    name: str | None = None

    model_config = ConfigDict(from_attributes=True)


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

    model_config = ConfigDict(from_attributes=True)


class ProjectSessionRef(BaseModel):
    id: UUID
    name: str

    model_config = ConfigDict(from_attributes=True)


class ProjectContentsResponse(BaseModel):
    """Everything a project holds, the blast radius a delete would take."""

    networks: list[ProjectNetworkRef]
    runs: list[ProjectRunRef]
    reports: list[ProjectReportRef]
    sessions: list[ProjectSessionRef]


class WorkdirEntryResponse(BaseModel):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None = None


class WorkdirListingResponse(BaseModel):
    """The immediate children of one workdir directory."""

    path: str
    entries: list[WorkdirEntryResponse]


class PromoteRequest(BaseModel):
    """Promote a produced workdir file into a project-owned network."""

    path: str
    run_id: UUID | None = None


class WorkspaceCreateRequest(BaseModel):
    """Create a project workspace by cloning ``workflow`` at ``ref``.

    ``workflow`` accepts a catalog model id or an http(s) git URL (unambiguous
    since a URL has a scheme). A falsy value (absent or empty) falls back to
    the app's default workflow on an unpinned project.
    """

    workflow: str | None = None
    ref: str | None = None


class WorkspaceStatusResponse(BaseModel):
    """Whether a project's workflow clone exists, and its pinned workflow.

    `pending` while a workflow is pinned but its clone has not landed yet.
    `failed` reports the last clone attempt's error text, and a retry (same
    url, or none) clears it back to `pending` until the clone lands.
    """

    status: Literal["absent", "pending", "ready", "failed"]
    error: str | None = None
    workflow_url: str | None = None
    workflow_ref: str | None = None
    workflow_sha: str | None = None


class DiffFileEntry(BaseModel):
    """One changed file in a workflow diff, with its rename origin and counts."""

    path: str
    status: Literal["added", "modified", "deleted", "renamed"]
    additions: int | None
    deletions: int | None
    old_path: str | None = None


class DiffSummaryResponse(BaseModel):
    """The workflow diff between two trees, anchored to the ground-truth pin."""

    base_sha: str
    from_tree: str
    to_tree: str
    files: list[DiffFileEntry]


class ProjectRegisterRequest(BaseModel):
    """Register the checkout at ``path``, cloning ``workflow`` into it first.

    Without ``workflow`` the directory must already be a checkout and is adopted
    synchronously. With one, ``path`` must be empty or absent and the clone runs
    as a background task.
    """

    path: str = Field(min_length=1)
    workflow: str | None = None
    ref: str | None = None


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
    is_personal: bool
    instance_visible: bool
    owners: list[UserPublicResponse]
    member_count: int
    network_count: int
    run_count: int
    report_count: int
    session_count: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AdminProjectListResponse(BaseModel):
    data: list[AdminProjectResponse]
    meta: ListMeta


class WorkflowCatalogEntryResponse(BaseModel):
    """One curated workflow, as the model dropdown shows it.

    Never carries a token value, only the ``private`` flag.
    """

    model: str
    display_name: str
    repo_url: str
    pinned_ref: str
    private: bool


class WorkflowCatalogResponse(BaseModel):
    """The curated catalog plus the instance's default workflow."""

    entries: list[WorkflowCatalogEntryResponse]
    default: str
