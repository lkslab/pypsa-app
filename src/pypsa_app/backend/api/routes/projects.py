"""Project routes. A project owns its contents, so deleting one takes them with it.

`local_router` carries the two routes that only make sense on the user's own
machine, adopting a directory as a project and browsing the filesystem to find
one. Server mode never mounts it.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import (
    StreamingResponse,
)
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    require_project,
)
from pypsa_app.backend.api.streaming import (
    directory_download_response,
    file_download_response,
    iter_upload_file,
)
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.schemas.common import FilteredListParams, MessageResponse
from pypsa_app.backend.schemas.project import (
    DirectoryListingResponse,
    ProjectContentsResponse,
    ProjectCreate,
    ProjectListResponse,
    ProjectOpenFileRequest,
    ProjectRegisterRequest,
    ProjectResponse,
    ProjectUpdate,
    WorkdirEntryResponse,
    WorkdirListingResponse,
    WorkdirRefreshRequest,
    WorkdirRefreshResponse,
    WorkflowCloneRequest,
    WorkflowStatusResponse,
)
from pypsa_app.backend.services.projects import delete
from pypsa_app.backend.services.projects.listing import list_projects_page
from pypsa_app.backend.services.projects.local import (
    browse_directory,
    open_network_file,
    register_project_dir,
)
from pypsa_app.backend.services.projects.project import (
    create_project,
    creation_model,
    owner_project_response,
    project_contents_response,
    project_response,
    update_project,
)
from pypsa_app.backend.services.projects.workdir import (
    WorkdirArchive,
    refresh_workdir,
    upload_workdir_file,
    workdir_download,
    workdir_listing,
)
from pypsa_app.backend.services.projects.workflow import (
    clone_project_workflow as queue_workflow_clone,
)
from pypsa_app.backend.services.projects.workflow import (
    workflow_status,
)

router = APIRouter()
local_router = APIRouter()


@router.get("/")
def list_projects(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectListResponse:
    """List projects with pagination and optional filtering."""
    return list_projects_page(db, user, filters)


@router.post("/", status_code=201)
def create_project_endpoint(
    body: ProjectCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectResponse:
    """Create a project owned by the caller.

    An absent or null ``name`` assigns the next free "Untitled project N". An
    absent ``model`` binds ``default_model``, an explicit null binds none, an
    unknown id is a 422 listing the registry ids.
    """
    model_id = creation_model(body.model, given="model" in body.model_fields_set)
    project = create_project(
        db, user, body.name, description=body.description, model_id=model_id
    )
    return owner_project_response(project, user)


@router.get("/{project_id}")
def get_project(
    auth: Annotated[Authorized[Project], Depends(require_project)],
) -> ProjectResponse:
    """Get a project by ID."""
    return project_response(auth.model, auth.access)


@router.get("/{project_id}/contents")
def get_project_contents(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectContentsResponse:
    """Everything the project holds, with only the caller's own chats."""
    return project_contents_response(db, auth.model, auth.user)


@router.patch("/{project_id}")
def update_project_endpoint(
    body: ProjectUpdate,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectResponse:
    """Update project properties. Owner (or admin) only."""
    project = update_project(db, auth.access, body)
    return project_response(project, auth.access)


@router.delete("/{project_id}")
async def delete_project(
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a project and everything in it.

    A registered project's directory is the user's, so deleting one removes
    the rows and the app-owned `.pypsa-app/` inside it, nothing else.
    """
    return await delete.delete_project(
        db, auth.access, add_task=background_tasks.add_task
    )


@local_router.post("/register", status_code=201)
async def register_project(
    body: ProjectRegisterRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectResponse:
    """Adopt a local directory that is already a checkout as a project."""
    project = await run_in_threadpool(register_project_dir, db, body.path, user)
    return owner_project_response(project, user)


@local_router.post("/open-file", status_code=201)
async def open_project_file(
    body: ProjectOpenFileRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectResponse:
    """Open one network file from disk as a new project holding a copy of it."""
    project = await run_in_threadpool(open_network_file, db, body.path, user)
    return owner_project_response(project, user)


@local_router.get(
    "/browse",
    dependencies=[Depends(get_active_user)],
)
def browse_directories(
    path: Annotated[
        str | None,
        Query(description="Absolute directory path, default the working directory"),
    ] = None,
) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI."""
    return browse_directory(path)


@router.post("/{project_id}/workflow", status_code=202)
async def clone_project_workflow(
    body: WorkflowCloneRequest,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkflowStatusResponse:
    """Clone the project's workflow into its workdir in the background.

    Needs the EDITOR role, a viewer is refused.
    """
    return await queue_workflow_clone(db, auth.access, body.workflow, body.ref)


@router.get("/{project_id}/workflow")
async def get_project_workflow(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkflowStatusResponse:
    """Report the project's workflow status."""
    return await workflow_status(db, auth.model)


@router.get("/{project_id}/workdir")
def list_project_workdir(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    path: Annotated[
        str, Query(description="Workdir-relative directory, default the root")
    ] = "",
) -> WorkdirListingResponse:
    """List the immediate children of one workdir directory."""
    return workdir_listing(db, auth.model, path)


@router.post("/{project_id}/workdir/refresh")
async def refresh_project_workdir(
    body: WorkdirRefreshRequest,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkdirRefreshResponse:
    """Re-index one source's files, or every source, keeping the last run's id.

    Answers 409 while a run is live and 404 for an unknown or inactive source.
    """
    return await refresh_workdir(db, auth.model, body.source)


@router.get("/{project_id}/workdir/{path:path}")
async def download_project_workdir_file(
    path: Annotated[str, PathParam(description="File path relative to the workdir")],
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for inline plain text"),
    ] = None,
) -> StreamingResponse:
    """Download a workdir file, or display inline with ?format=text.

    A PNG, JPEG, GIF or WebP image is served inline with its image type, so a
    report can embed it by relative path. A directory downloads as a zip once
    every file in it is on the hub. A file that lives only on a compute backend
    is fetched first when small. Otherwise the answer
    is an error body with `state`, `size` and `source`: 409 remote, live or filling,
    413 too_large, 404 missing. For a directory `size` is the sum.
    """
    target = await workdir_download(db, auth.model, path)
    if isinstance(target, WorkdirArchive):
        return directory_download_response(target)
    return file_download_response(target, path, output_format)


@router.post("/{project_id}/workdir/files", status_code=201)
def upload_project_workdir_file(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    file: UploadFile,
    path: Annotated[str, Form(description="Workdir-relative destination")],
    db: Annotated[Session, Depends(get_db)],
) -> WorkdirEntryResponse:
    """Upload a file to a workdir-relative path. Needs a workflow checkout."""
    return upload_workdir_file(db, auth.access, path, iter_upload_file(file))
