"""Project routes. A project owns its contents, so deleting one takes them with it.

`local_router` carries the two routes that only make sense on the user's own
machine, adopting a directory as a project and browsing the filesystem to find
one. Server mode never mounts it.
"""

import contextlib
import logging
import posixpath
import re
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_db,
    load_run,
    require_permission,
    require_project,
)
from pypsa_app.backend.api.pagination import FilteredListParams
from pypsa_app.backend.models import Network, Permission, Project, User
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import NetworkResponse
from pypsa_app.backend.schemas.project import (
    DiffFileEntry,
    DiffSummaryResponse,
    DirectoryEntry,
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
from pypsa_app.backend.services.config_deviations import compute_deviations
from pypsa_app.backend.services.network_import import commit_imported_network
from pypsa_app.backend.services.project import (
    delete_project_cascade,
    list_projects_page,
    project_contents,
)
from pypsa_app.backend.services.project_registry import (
    RegistrationError,
    register_project_dir,
)
from pypsa_app.backend.services.project_workdir import (
    WorkspaceNotReadyError,
    has_workflow_clone,
    list_workdir,
    promote_network,
    resolve_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.services.record import SUPPORTED_SOURCE_SUFFIXES
from pypsa_app.backend.services.workdir_git import (
    GitReadError,
    commit_tree_of,
    diff_summary,
    file_patch,
    head_sha,
    show_file,
    snapshot_tree,
)
from pypsa_app.backend.services.workspace import (
    ensure_ground_truth,
    workspace_status,
)
from pypsa_app.backend.settings import runs_deps_installed, settings
from pypsa_app.backend.tasks import (
    create_workspace_flow,
    queue_task,
    register_cloned_workflow_flow,
)
from pypsa_app.backend.utils.validation import InvalidPathError, is_http_git_url

router = APIRouter()
local_router = APIRouter()
logger = logging.getLogger(__name__)


def _iter_file(path: Path, chunk_size: int = 65536) -> Iterator[bytes]:
    """Yield a local file in chunks for a streaming download."""
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            yield chunk


def _iter_upload_file(file: UploadFile, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yield an incoming upload in chunks."""
    while chunk := file.file.read(chunk_size):
        yield chunk


def file_download_response(
    file_path: Path, rel_path: str, output_format: Literal["text"] | None
) -> StreamingResponse:
    """Stream a workdir file as an attachment, or inline with ?format=text.

    Shared by the project workdir and run output download routes so both
    sanitize the filename and set the disposition the same way.
    """
    if not file_path.is_file():
        raise HTTPException(404, "File not found")
    if output_format == "text":
        return StreamingResponse(
            _iter_file(file_path),
            media_type="text/plain",
            headers={"Content-Disposition": "inline"},
        )
    filename = urllib.parse.quote(
        re.sub(r'[\x00-\x1f\x7f"\\;]', "_", rel_path.rsplit("/", 1)[-1])
    )
    return StreamingResponse(
        _iter_file(file_path),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.get("/")
def list_projects(
    filters: Annotated[FilteredListParams, Depends()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.PROJECTS_VIEW))],
) -> ProjectListResponse:
    """List projects with pagination and optional filtering."""
    return list_projects_page(db, user, filters)


@router.post("/", response_model=ProjectResponse, status_code=201)
def create_project(
    body: ProjectCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.PROJECTS_MODIFY))],
) -> Project:
    """Create a project owned by the caller."""
    project = Project(
        user_id=user.id,
        name=body.name,
        description=body.description,
        visibility=body.visibility,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
) -> Project:
    """Get a project by ID."""
    return auth.model


@router.get("/{project_id}/contents")
def get_project_contents(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectContentsResponse:
    """Everything the project holds, as the delete dialog and outline need it."""
    contents = project_contents(db, auth.model)
    return ProjectContentsResponse.model_validate(contents, from_attributes=True)


@router.patch("/{project_id}", response_model=ProjectResponse)
def update_project(
    body: ProjectUpdate,
    auth: Annotated[Authorized[Project], Depends(require_project("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> Project:
    """Update project properties. Only owner or admin can update."""
    project = auth.model

    # Presence rather than value. An explicit null clears the description,
    # while an absent field leaves what is there.
    sent = body.model_fields_set
    if body.name is not None:
        project.name = body.name
    if "description" in sent:
        project.description = body.description
    if body.visibility is not None:
        project.visibility = body.visibility

    db.commit()
    db.refresh(project)
    return project


@router.delete("/{project_id}")
def delete_project(
    auth: Annotated[Authorized[Project], Depends(require_project("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a project and everything in it.

    A registered project's directory is the user's, so deleting one only
    forgets it, the rows go and nothing inside the directory is touched.
    """
    project = auth.model
    project_id = project.id
    registered = project.path is not None
    try:
        delete_project_cascade(project, db)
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
    user: Annotated[User, Depends(require_permission(Permission.PROJECTS_MODIFY))],
) -> Project | JSONResponse:
    """Adopt a local directory as a project, cloning a workflow into it first.

    Without a workflow this is synchronous, the directory is already a
    checkout. With one, the clone runs as a background task and the response
    is the usual queued envelope.
    """
    if body.workflow is not None:
        queued = await queue_task(
            register_cloned_workflow_flow,
            owner=user,
            db=db,
            path=body.path,
            workflow_url=body.workflow,
            ref=body.ref,
            user_id=str(user.id),
        )
        return JSONResponse(status_code=202, content=queued.model_dump())
    try:
        return register_project_dir(db, Path(body.path), user)
    except RegistrationError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


def _is_git_repo(path: Path) -> bool:
    """Whether a directory is a checkout, tolerating one we cannot look into."""
    try:
        return (path / ".git").is_dir()
    except OSError:
        return False


@local_router.get(
    "/browse",
    dependencies=[Depends(require_permission(Permission.PROJECTS_VIEW))],
)
def browse_directories(
    path: Annotated[
        str | None,
        Query(description="Absolute directory path, default the working directory"),
    ] = None,
) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI.

    Directories and registerable network files (`.nc`, `.h5`, `.xlsx`).
    Dot-prefixed names stay hidden, the same rule the workdir listing applies.
    """
    root = Path(path).expanduser() if path else Path.cwd()
    if not root.is_absolute():
        raise HTTPException(422, "path must be absolute")
    if not root.is_dir():
        raise HTTPException(404, f"Directory not found: {root}")
    try:
        children = sorted(root.iterdir(), key=lambda child: child.name.lower())
    except OSError as exc:
        raise HTTPException(403, f"Directory not readable: {root}") from exc

    entries = []
    for child in children:
        if child.name.startswith("."):
            continue
        if child.is_dir():
            entries.append(
                DirectoryEntry(
                    name=child.name,
                    path=str(child),
                    kind="dir",
                    is_git_repo=_is_git_repo(child),
                )
            )
        elif child.is_file() and child.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES:
            entries.append(
                DirectoryEntry(name=child.name, path=str(child), kind="file")
            )
    # Directories first, so the way down the tree is not buried in files.
    entries.sort(key=lambda entry: entry.kind != "dir")
    parent = str(root.parent) if root.parent != root else None
    return DirectoryListingResponse(path=str(root), parent=parent, entries=entries)


def resolve_workspace_workflow(project: Project, workflow: str | None) -> str:
    """The workflow url to clone, validated. 409 on a pin conflict, 422 on a bad url.

    Shared with the agent back-channel so both surfaces validate identically. A
    pinned project ignores a matching url and rejects a different one; an unpinned
    one needs an http(s) url to clone.
    """
    if project.workflow_url is not None:
        if workflow and workflow != project.workflow_url:
            raise HTTPException(
                409, "project is already pinned to a different workflow"
            )
        return project.workflow_url
    if not workflow:
        raise HTTPException(409, "project has no workflow; pass one to clone")
    if not is_http_git_url(workflow):
        raise HTTPException(422, "workflow must be an http(s) git URL")
    return workflow


@router.post("/{project_id}/workspace", status_code=202)
async def create_project_workspace(
    body: WorkspaceCreateRequest,
    auth: Annotated[Authorized[Project], Depends(require_project("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> TaskQueuedResponse:
    """Clone and pin the project's workflow in the background. Once per project."""
    if not runs_deps_installed():
        raise HTTPException(501, "Runs support is not installed")
    project = auth.model
    if workspace_status(project) == "ready" or project.workflow_sha is not None:
        raise HTTPException(409, "project already has a workspace")
    workflow_url = resolve_workspace_workflow(project, body.workflow)
    return await queue_task(
        create_workspace_flow,
        owner=auth.user,
        db=db,
        project_id=str(project.id),
        workflow_url=workflow_url,
        ref=body.ref,
    )


@router.get("/{project_id}/workspace")
def get_project_workspace(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
    db: Annotated[Session, Depends(get_db)],
) -> WorkspaceStatusResponse:
    """Report the workspace status, repairing a missing pin off the clone first."""
    project = auth.model
    # A clone still materializing has no resolvable HEAD yet. The pin fills
    # in once it lands. Report the status we can rather than 500 a poll.
    with contextlib.suppress(GitReadError):
        ensure_ground_truth(db, project)
    return WorkspaceStatusResponse(
        status=workspace_status(project),
        workflow_url=project.workflow_url,
        workflow_ref=project.workflow_ref,
        workflow_sha=project.workflow_sha,
    )


@router.get("/{project_id}/diff")
def get_project_diff(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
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
    try:
        pin = ensure_ground_truth(db, project)
        base_sha = pin if pin is not None else head_sha(project)
        if base_sha is None:
            raise HTTPException(404, "project workspace has no commits")
        from_tree = commit_tree_of(project, from_ if from_ is not None else base_sha)
        to_tree = (
            commit_tree_of(project, to) if to is not None else snapshot_tree(project)
        )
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
    except GitReadError as exc:
        raise HTTPException(422, str(exc)) from exc
    return DiffSummaryResponse(
        base_sha=base_sha, from_tree=from_tree, to_tree=to_tree, files=files
    )


@router.get("/{project_id}/diff/file", response_class=PlainTextResponse)
def get_project_diff_file(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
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
    try:
        from_tree = commit_tree_of(project, from_)
        to_tree = commit_tree_of(project, to)
        patch = file_patch(project, from_tree, to_tree, path)
    except GitReadError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not patch:
        raise HTTPException(404, "path not changed in this diff")
    return PlainTextResponse(patch)


@router.get("/{project_id}/config/deviations")
def get_project_config_deviations(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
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
    try:
        user_path = resolve_workdir_file(project, configfile)
        user_yaml = user_path.read_text()
    except (InvalidPathError, OSError) as exc:
        raise HTTPException(404, "configfile not found in the workspace") from exc
    try:
        deviations = compute_deviations(default_yaml, user_yaml)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return ConfigDeviationsResponse(
        base_sha=pin,
        configfile=configfile,
        default_config_path=settings.workflow_default_config,
        deviations=deviations,
    )


@router.get("/{project_id}/workdir")
def list_project_workdir(
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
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
    auth: Annotated[Authorized[Project], Depends(require_project("read"))],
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
    auth: Annotated[Authorized[Project], Depends(require_project("modify"))],
    file: UploadFile,
    path: Annotated[str, Form(description="Workdir-relative destination")],
) -> WorkdirEntryResponse:
    """Upload a file to a workdir-relative path. Needs a materialized workspace."""
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    try:
        entry = write_workdir_file(auth.model, path, _iter_upload_file(file), max_bytes)
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        # The only remaining service-level refusal is a size overflow.
        status = 413 if "too large" in str(exc) else 422
        raise HTTPException(status, str(exc)) from exc
    return WorkdirEntryResponse(
        name=entry.name, path=entry.path, kind=entry.kind, size=entry.size
    )


@router.post(
    "/{project_id}/promote",
    response_model=NetworkResponse,
    status_code=201,
)
def promote_project_network(
    body: PromoteRequest,
    auth: Annotated[Authorized[Project], Depends(require_project("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> Network:
    """Promote a produced network file into a project network, linking its run."""
    run = None
    if body.run_id is not None:
        run = load_run(db, body.run_id)
        if run is None or run.project_id != auth.model.id:
            raise HTTPException(422, "run does not belong to this project")
    try:
        network = promote_network(db, auth.model, body.path, auth.user, run)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    commit_imported_network(db, network)
    db.refresh(network)
    return network
