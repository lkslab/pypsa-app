"""FastAPI dependencies"""

from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path as FsPath
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Path, Query, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.cookies import request_session_id
from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnauthenticatedError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    AgentSession,
    ComputeBackendRow,
    Project,
    ProjectRole,
    Report,
    Run,
    User,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.access.policy import Access, is_admin, require
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)
from pypsa_app.backend.services.accounts.auth import require_active
from pypsa_app.backend.services.agent.session import get_own_session
from pypsa_app.backend.services.agent.session_log import SessionLog
from pypsa_app.backend.services.networks.records import require_network
from pypsa_app.backend.services.reports.document import load_report
from pypsa_app.backend.services.runs.queries import load_run
from pypsa_app.backend.services.runs.tokens import RunGrant, resolve_run_token
from pypsa_app.backend.settings import settings


def get_db() -> Generator[Session]:
    """FastAPI dependency for database sessions"""
    db = new_session()
    try:
        yield db
    finally:
        db.close()


def get_session_log(request: Request) -> SessionLog:
    """The session log, set on ``app.state`` by ``create_app``."""
    log: SessionLog = request.app.state.session_log
    return log


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Return the authenticated user, or None when there is no valid identity.

    Passes through the 503 `UnavailableError` resolve_current_user raises on a
    session store outage. Identity is resolved once per request and only the
    user *id* is cached on request.state, so a second call (a route dependency
    after the rate-limit middleware) re-reads the row from its own session
    rather than handing back a detached one from a session that has since
    closed.
    """
    if hasattr(request.state, "user_id"):
        user_id = request.state.user_id
        return db.get(User, user_id) if user_id is not None else None

    user = resolve_current_user(db, request_session_id(request))
    request.state.user_id = user.id if user is not None else None
    return user


def get_active_user(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active (ACTIVE status) user. Raises 401/403."""
    return require_active(user)


def require_admin(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active instance admin. Raises 401/403."""
    user = require_active(user)
    if not is_admin(user):
        msg = "You don't have permission to perform this action."
        raise ForbiddenError(msg)
    return user


@dataclass
class Authorized[T]:
    """Bundle of a resource, the authenticated user, and how they reached it."""

    model: T
    user: User
    access: Access


def _http_access(
    request: Request, user: User, project: Project | None, *, not_found: str
) -> Access:
    """The project ladder under this request, audited as ``METHOD path``.

    Every method but GET, HEAD and OPTIONS counts as a write.
    """
    return resolve_access(
        user,
        project,
        not_found=not_found,
        action=f"{request.method} {request.url.path}",
        write=request.method not in {"GET", "HEAD", "OPTIONS"},
    )


def require_project(
    request: Request,
    project_id: UUID = Path(..., description="Project UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[Project]:
    """Authenticate, fetch the project, resolve the caller's access to it."""
    project = load_project_for_access(db, project_id)
    access = _http_access(request, user, project, not_found="Project not found")
    return Authorized(model=cast("Project", project), user=user, access=access)


NetworkPath = Annotated[
    str, Query(description="The network record's path inside the project's workdir")
]


def require_record(
    auth: Annotated[Authorized[Project], Depends(require_project)], path: NetworkPath
) -> FsPath:
    """The record directory of the network at `path`, or 404."""
    return require_network(auth.model, path)


RecordDir = Annotated[FsPath, Depends(require_record)]


def get_scratch_dir() -> FsPath:
    """The installed settings' scratch directory for per-request temp files."""
    return settings.scratch_path


ScratchDir = Annotated[FsPath, Depends(get_scratch_dir)]


def require_editable_session(
    request: Request,
    session_id: UUID = Path(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[AgentSession]:
    """The caller's own session with their access to its project."""
    session = get_own_session(db, user, session_id)
    access = _http_access(request, user, session.project, not_found="Session not found")
    return Authorized(model=session, user=user, access=access)


def resolve_body_project(
    db: Session, user: User, project_id: UUID, *, request: Request
) -> Access:
    """The access to the project a required body field names."""
    project = load_project_for_access(db, project_id)
    return _http_access(request, user, project, not_found="Project not found")


def require_report(
    request: Request,
    report_id: UUID = Path(..., description="Report UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[Report]:
    """Authenticate, fetch the report, resolve access on its project.

    Its role follows its project's alone, not the networks it references.
    """
    report = load_report(db, report_id)
    if report is None:
        msg = "Report not found"
        raise NotFoundError(msg)
    access = _http_access(request, user, report.project, not_found="Report not found")
    return Authorized(model=report, user=user, access=access)


def require_run(
    request: Request,
    run_id: UUID = Path(..., description="Run UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[Run]:
    """Authenticate, fetch the run, resolve access on its project.

    404 for a missing run and for one whose project the caller has no role on.
    """
    run = load_run(db, run_id)
    if run is None:
        msg = "Run not found"
        raise NotFoundError(msg)
    access = _http_access(request, user, run.project, not_found="Run not found")
    return Authorized(model=run, user=user, access=access)


def admin_backend(
    backend_id: UUID = Path(..., description="Backend UUID"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),  # noqa: ARG001 admin gate runs before the lookup
) -> ComputeBackendRow:
    """Fetch a backend by ID for an admin. 404 if missing.

    The admin gate runs first, so a non-admin gets 403 whether or not it exists.
    """
    backend = db.get(ComputeBackendRow, backend_id)
    if not backend:
        msg = "Backend not found"
        raise NotFoundError(msg)
    return backend


def admin_user(
    user_id: UUID = Path(..., description="User UUID"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),  # noqa: ARG001 admin gate runs before the lookup
) -> User:
    """Fetch a user by ID for an admin. 404 if missing."""
    user = db.get(User, user_id)
    if not user:
        msg = "User not found"
        raise NotFoundError(msg)
    return user


def require_run_token(
    request: Request, db: Annotated[Session, Depends(get_db)]
) -> RunGrant:
    """The grant of the run whose bearer token the request carries.

    Raises 401 on a missing, unknown or expired token.
    """
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        msg = "missing run token"
        raise UnauthenticatedError(msg)
    grant = resolve_run_token(db, token, now=utcnow())
    if grant is None:
        msg = "unknown or expired run token"
        raise UnauthenticatedError(msg)
    return grant


FOREIGN_PROJECT_MSG = "the run token belongs to another project"


@dataclass
class StoreCaller:
    """Who reaches a store route: a run (token) or a user (session).

    ``project_id`` is the run's project, or the path's project for a session;
    a session on a route without a project in its path leaves it None.
    """

    project_id: UUID | None
    run_id: UUID | None
    user: User | None
    access: Access | None = None


def require_run_token_or_session(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> StoreCaller:
    """A run token resolved against the path's project, else a session.

    A token for another project is 403. A session needs viewer on the path's
    project to read and editor to write.
    """
    path_project = request.path_params.get("project_id")
    path_id = UUID(str(path_project)) if path_project is not None else None
    if request.headers.get("Authorization"):
        grant = require_run_token(request, db)
        if path_id is not None and grant.project_id != path_id:
            raise ForbiddenError(FOREIGN_PROJECT_MSG)
        return StoreCaller(grant.project_id, grant.run_id, None)
    user = require_active(user)
    if path_id is None:
        return StoreCaller(None, None, user)
    access = resolve_body_project(db, user, path_id, request=request)
    require(
        access, ProjectRole.VIEWER if request.method == "GET" else ProjectRole.EDITOR
    )
    return StoreCaller(path_id, None, user, access)


def require_store_upload(
    request: Request,
    db: Session,
    caller: StoreCaller,
    project_id: UUID | None,
) -> None:
    """Let a session through only for a body project it may edit.

    A run passes unless its body names a project other than the token's (403).
    """
    if caller.run_id is not None:
        if project_id is not None and project_id != caller.project_id:
            raise ForbiddenError(FOREIGN_PROJECT_MSG)
        return
    if project_id is None or caller.user is None:
        msg = "a session upload names its project_id"
        raise UnprocessableError(msg)
    access = resolve_body_project(db, caller.user, project_id, request=request)
    require(access, ProjectRole.EDITOR)


__all__ = [
    "Authorized",
    "NetworkPath",
    "RecordDir",
    "StoreCaller",
    "admin_backend",
    "admin_user",
    "get_active_user",
    "get_current_user_optional",
    "get_db",
    "require_admin",
    "require_editable_session",
    "require_project",
    "require_record",
    "require_report",
    "require_run",
    "require_run_token",
    "require_run_token_or_session",
    "require_store_upload",
    "resolve_body_project",
]
