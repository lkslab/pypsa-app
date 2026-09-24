"""Project routes. A project owns its contents, so deleting one takes them with it.

`local_router` carries the two routes that only make sense on the user's own
machine, adopting a directory as a project and browsing the filesystem to find
one. Server mode never mounts it.
"""

import contextlib
import logging
import posixpath
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_backend_registry,
    get_db,
    load_run,
    require_project,
)
from pypsa_app.backend.api.utils.streaming import (
    file_download_response,
    iter_upload_file,
)
from pypsa_app.backend.models import Project, ProjectRole, User
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.policy import Access
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.figures import FigureListItemResponse
from pypsa_app.backend.schemas.network import NetworkResponse
from pypsa_app.backend.schemas.project import (
    DiffFileEntry,
    DiffSummaryResponse,
    DirectoryListingResponse,
    ProjectContentsResponse,
    ProjectCreate,
    ProjectListResponse,
    ProjectRegisterRequest,
    ProjectResponse,
    ProjectUpdate,
    PromoteRequest,
    WorkdirEntryResponse,
    WorkdirListingResponse,
    WorkspaceCreateRequest,
    WorkspaceStatusResponse,
)
from pypsa_app.backend.schemas.run import ConfigDeviationsResponse
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.services.figure_bundles import (
    FigureBundleError,
    list_bundles,
    read_bundle,
)
from pypsa_app.backend.services.networks.importer import commit_imported_network
from pypsa_app.backend.services.networks.queries import network_response
from pypsa_app.backend.services.projects.config_deviations import compute_deviations
from pypsa_app.backend.services.projects.git import (
    commit_tree_of,
    diff_summary,
    file_patch,
    head_sha,
    show_file,
    snapshot_tree,
)
from pypsa_app.backend.services.projects.project import (
    PersonalProjectError,
    create_project,
    delete_project_cascade,
    list_projects_page,
    project_contents,
    project_response,
    update_project,
)
from pypsa_app.backend.services.projects.registry import (
    browse_directory,
    register_project_dir,
)
from pypsa_app.backend.services.projects.workdir import (
    has_workflow_clone,
    list_workdir,
    project_figure_file_path,
    project_figure_json_path,
    promote_network,
    read_workdir_text,
    resolve_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.services.projects.workspace import (
    begin_workspace_attempt,
    ensure_ground_truth,
    pin_workspace_workflow,
    record_workspace_failure,
    workspace_status,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import (
    create_workspace_flow,
    queue_task,
    regenerate_figure_flow,
    register_cloned_workflow_flow,
)
from pypsa_app.backend.utils.errors import sanitize_task_error

router = APIRouter()
local_router = APIRouter()
logger = logging.getLogger(__name__)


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
    """Create a project owned by the caller."""
    project = create_project(
        db, owner=user, name=body.name, description=body.description
    )
    return project_response(
        project,
        Access(role=ProjectRole.OWNER, via_admin=False),
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )


@router.get("/{project_id}")
def get_project(
    auth: Annotated[Authorized[Project], Depends(require_project())],
) -> ProjectResponse:
    """Get a project by ID."""
    return project_response(
        auth.model,
        auth.access,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )


@router.get("/{project_id}/contents")
def get_project_contents(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectContentsResponse:
    """Everything the project holds, as the delete dialog and outline need it.

    Subagent child sessions are hidden here, since they aren't a chat a user
    picks from. Only the cascade (``include_subagents`` default) needs to see them.
    """
    contents = project_contents(db, auth.model, include_subagents=False)
    return ProjectContentsResponse.model_validate(contents, from_attributes=True)


@router.patch("/{project_id}")
def update_project_endpoint(
    body: ProjectUpdate,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.OWNER))],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectResponse:
    """Update project properties. Owner (or admin) only.

    A personal project's name cannot be changed, only its description and
    instance_visible.
    """
    visible_enabled = settings.sharing_instance_visible_enabled
    project = update_project(
        db,
        auth.model,
        body,
        actor=auth.user,
        instance_visible_enabled=visible_enabled,
    )
    return project_response(
        project, auth.access, instance_visible_enabled=visible_enabled
    )


@router.delete("/{project_id}")
def delete_project(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.OWNER))],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> MessageResponse:
    """Delete a project and everything in it.

    A registered project's directory is the user's, so deleting one only
    forgets it, the rows go and nothing inside the directory is touched. A
    personal project refuses instead, since it cascades away with the user
    rather than being deleted on its own.
    """
    project = auth.model
    if project.is_personal:
        raise PersonalProjectError
    project_id = project.id
    registered = project.path is not None
    try:
        delete_project_cascade(project, db, registry)
    except Exception as exc:
        # Deletes commit per object, so a failure leaves the project partly
        # emptied. Undo only what is still pending and report the failure.
        db.rollback()
        logger.exception("Project delete failed", extra={"project_id": str(project_id)})
        raise HTTPException(500, "Failed to delete project") from exc
    return MessageResponse(
        message="Project unregistered" if registered else "Project deleted"
    )


@local_router.post(
    "/register",
    response_model=ProjectResponse,
    status_code=201,
    responses={202: {"model": TaskQueuedResponse, "description": "Clone queued"}},
)
async def register_project(
    body: ProjectRegisterRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> ProjectResponse | JSONResponse:
    """Adopt a local directory as a project, cloning a workflow into it first.

    Without a workflow this is synchronous, the directory is already a
    checkout. With one, the clone runs as a background task and the response
    is the usual queued envelope. Either way the caller ends up an owner, so
    the response's access can be a plain OWNER role.
    """
    if body.workflow is not None:
        queued = await queue_task(
            register_cloned_workflow_flow,
            owner=user,
            db=db,
            label=f"Clone into {body.path}",
            path=body.path,
            workflow_url=body.workflow,
            ref=body.ref,
            user_id=str(user.id),
        )
        return JSONResponse(status_code=202, content=queued.model_dump())
    project = await run_in_threadpool(
        register_project_dir, db, Path(body.path), user, registry
    )
    return project_response(
        project,
        Access(role=ProjectRole.OWNER, via_admin=False),
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )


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


@router.post("/{project_id}/workspace", status_code=202)
async def create_project_workspace(
    body: WorkspaceCreateRequest,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> TaskQueuedResponse:
    """Clone and pin the project's workflow in the background. Once per project."""
    project = auth.model
    if workspace_status(project) == "ready" or project.workflow_sha is not None:
        raise HTTPException(409, "project already has a workspace")
    workflow_url, ref = pin_workspace_workflow(db, project, body.workflow, body.ref)
    begin_workspace_attempt(db, project)
    try:
        return await queue_task(
            create_workspace_flow,
            owner=auth.user,
            db=db,
            label="Workspace clone",
            project_id=str(project.id),
            workflow_url=workflow_url,
            ref=ref,
        )
    except Exception as exc:
        # The pin already committed above, so if it never even made it onto a
        # queue, nothing else will ever run the flow's own failure path.
        record_workspace_failure(project.id, sanitize_task_error(exc))
        raise


@router.get("/{project_id}/workspace")
def get_project_workspace(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> WorkspaceStatusResponse:
    """Report the workspace status, repairing a missing pin off the clone first."""
    project = auth.model
    # A clone still materializing has no resolvable HEAD yet. The pin fills
    # in once it lands. Report the status we can rather than 500 a poll.
    with contextlib.suppress(GitError):
        ensure_ground_truth(db, project)
    return WorkspaceStatusResponse(
        status=workspace_status(project),
        error=project.workspace_error,
        workflow_url=project.workflow_url,
        workflow_ref=project.workflow_ref,
        workflow_sha=project.workflow_sha,
    )


@router.get("/{project_id}/diff")
def get_project_diff(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
    from_: Annotated[str | None, Query(alias="from")] = None,
    to: Annotated[str | None, Query()] = None,
) -> DiffSummaryResponse:
    """Summarize the workflow diff against the pin, or an explicit tree pair.

    Defaults compare the ground-truth pin against a fresh snapshot of the live
    working tree. Explicit from/to (commit or tree SHAs) replay a past delta.
    base_sha always echoes the pin, or the clone HEAD when no pin exists yet.
    """
    project = auth.model
    if not has_workflow_clone(project):
        raise HTTPException(404, "project has no workspace")
    pin = ensure_ground_truth(db, project)
    base_sha = pin if pin is not None else head_sha(project)
    if base_sha is None:
        raise HTTPException(404, "project workspace has no commits")
    from_tree = commit_tree_of(project, from_ if from_ is not None else base_sha)
    to_tree = commit_tree_of(project, to) if to is not None else snapshot_tree(project)
    files = [
        DiffFileEntry(
            path=change.path,
            status=change.status,
            additions=change.additions,
            deletions=change.deletions,
            old_path=change.old_path,
        )
        for change in diff_summary(project, from_tree, to_tree)
    ]
    return DiffSummaryResponse(
        base_sha=base_sha, from_tree=from_tree, to_tree=to_tree, files=files
    )


@router.get("/{project_id}/diff/file", response_class=PlainTextResponse)
def get_project_diff_file(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: Annotated[str, Query(description="Workflow-relative file path")],
    from_: Annotated[str, Query(alias="from")],
    to: Annotated[str, Query()],
) -> PlainTextResponse:
    """The unified patch for one path between two trees the summary reported.

    from/to are required so a patch describes the same snapshot as its summary.
    A path unchanged between the two trees is a 404.
    """
    project = auth.model
    if not has_workflow_clone(project):
        raise HTTPException(404, "project has no workspace")
    from_tree = commit_tree_of(project, from_)
    to_tree = commit_tree_of(project, to)
    patch = file_patch(project, from_tree, to_tree, path)
    if not patch:
        raise HTTPException(404, "path not changed in this diff")
    return PlainTextResponse(patch)


@router.get("/{project_id}/config/deviations")
def get_project_config_deviations(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
    configfile: Annotated[str, Query(description="Workflow-relative config path")],
) -> ConfigDeviationsResponse:
    """How a live working-tree config deviates from the workflow's stock default.

    The user side is the live file in the checkout, the default side is read from
    the pinned commit, so editing the default in the tree never moves the baseline.
    """
    project = auth.model
    pin = ensure_ground_truth(db, project)
    if pin is None or not has_workflow_clone(project):
        raise HTTPException(404, "project has no workspace")
    default_yaml = show_file(project, pin, settings.workflow_default_config)
    if default_yaml is None:
        raise HTTPException(404, "default config is absent at the pinned commit")
    user_yaml = read_workdir_text(
        project, configfile, missing_detail="configfile not found in the workspace"
    )
    deviations = compute_deviations(default_yaml, user_yaml)
    return ConfigDeviationsResponse(
        base_sha=pin,
        configfile=configfile,
        default_config_path=settings.workflow_default_config,
        deviations=deviations,
    )


@router.get("/{project_id}/workdir")
def list_project_workdir(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: Annotated[
        str, Query(description="Workdir-relative directory, default the root")
    ] = "",
) -> WorkdirListingResponse:
    """List the immediate children of one workdir directory."""
    entries = [
        WorkdirEntryResponse(
            name=entry.name, path=entry.path, kind=entry.kind, size=entry.size
        )
        for entry in list_workdir(auth.model, path)
    ]
    normalized = posixpath.normpath(path)
    return WorkdirListingResponse(
        path="" if normalized == "." else normalized, entries=entries
    )


@router.get("/{project_id}/workdir/{path:path}")
def download_project_workdir_file(
    path: Annotated[str, PathParam(description="File path relative to the workdir")],
    auth: Annotated[Authorized[Project], Depends(require_project())],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for inline plain text"),
    ] = None,
) -> StreamingResponse:
    """Download a workdir file, or display inline with ?format=text."""
    file_path = resolve_workdir_file(auth.model, path)
    return file_download_response(file_path, path, output_format)


@router.post("/{project_id}/workdir/files", status_code=201)
def upload_project_workdir_file(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    file: UploadFile,
    path: Annotated[str, Form(description="Workdir-relative destination")],
) -> WorkdirEntryResponse:
    """Upload a file to a workdir-relative path. Needs a materialized workspace."""
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    entry = write_workdir_file(auth.model, path, iter_upload_file(file), max_bytes)
    return WorkdirEntryResponse(
        name=entry.name, path=entry.path, kind=entry.kind, size=entry.size
    )


@router.get("/{project_id}/figures")
def list_project_figures(
    auth: Annotated[Authorized[Project], Depends(require_project())],
) -> list[FigureListItemResponse]:
    """List a project's figure bundles, newest-updated first."""
    return [
        FigureListItemResponse(figure_id=item.figure_id, **item.meta.model_dump())
        for item in list_bundles(auth.model)
    ]


@router.get("/{project_id}/figures/{figure_id}/figure.json")
def get_project_figure(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    figure_id: str,
) -> FileResponse:
    """Serve a phase-3 bundle's figure.json, read-only ahead of its write path.

    The bundle layout lives under the app-owned tree, so this is the same
    inline-with-nosniff shape the agent's session figures get, minus the
    sandbox CSP since a figure.json is JSON data, never markup.
    """
    path = project_figure_json_path(auth.model, figure_id)
    if not path.is_file():
        raise HTTPException(404, "Figure not found")
    return FileResponse(
        path,
        media_type="application/json",
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{project_id}/figures/{figure_id}/meta.json")
def get_project_figure_meta(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    figure_id: str,
) -> FileResponse:
    """Serve a bundle's meta.json, the same inline-with-nosniff shape as the
    figure.json route above."""
    path = project_figure_file_path(auth.model, figure_id, "meta.json")
    if not path.is_file():
        raise HTTPException(404, "Figure not found")
    return FileResponse(
        path,
        media_type="application/json",
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{project_id}/figures/{figure_id}/regenerate", status_code=202)
async def regenerate_project_figure(
    figure_id: str,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> TaskQueuedResponse:
    """Queue a rerun of a bundle's stored script, the human pill's Regenerate.

    Refuses up front, before queuing, when code execution is disabled
    instance-wide, rather than queue a flow that is doomed to fail. 404s an
    unknown bundle before ever queuing too, the same check the tools use to
    read one back.
    """
    if not settings.agent_exec_active:
        msg = "Code execution is disabled on this instance"
        raise FigureBundleError(msg)
    project = auth.model
    await run_in_threadpool(read_bundle, project, figure_id)
    return await queue_task(
        regenerate_figure_flow,
        owner=auth.user,
        db=db,
        label="Figure regeneration",
        project_id=str(project.id),
        figure_id=figure_id,
        user_id=str(auth.user.id),
    )


@router.post("/{project_id}/promote", status_code=201)
def promote_project_network(
    body: PromoteRequest,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> NetworkResponse:
    """Promote a produced network file into a project network, linking its run."""
    run = None
    if body.run_id is not None:
        run = load_run(db, body.run_id)
        if run is None or run.project_id != auth.model.id:
            raise HTTPException(422, "run does not belong to this project")
    network = promote_network(db, auth.model, body.path, run)
    commit_imported_network(db, network)
    db.refresh(network)
    return network_response(network, auth.access)
