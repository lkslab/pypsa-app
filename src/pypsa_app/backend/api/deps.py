"""FastAPI dependencies"""

import enum
import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import Depends, HTTPException, Path, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Network,
    Permission,
    Project,
    ProjectRole,
    Report,
    Run,
    SnakedispatchBackend,
    User,
    UserStatus,
    Visibility,
)
from pypsa_app.backend.permissions import has_permission, is_admin
from pypsa_app.backend.policy import Access, effective_role, satisfies
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.services.backend_registry import BackendRegistry
from pypsa_app.backend.services.project import ensure_personal_project

logger = logging.getLogger(__name__)


def get_db() -> Generator[Session]:
    """FastAPI dependency for database sessions"""
    db = new_session()
    try:
        yield db
    finally:
        db.close()


def get_backend_registry(request: Request) -> BackendRegistry:
    """The process-wide backend registry, set on ``app.state`` by ``create_app``."""
    registry: BackendRegistry = request.app.state.backend_registry
    return registry


def get_turn_registry(request: Request) -> TurnRegistry:
    """The process-wide agent turn registry, set on ``app.state`` by ``create_app``."""
    turns: TurnRegistry = request.app.state.turns
    return turns


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Return the authenticated user, or None when there is no valid identity.

    Passes through the 503 resolve_current_user raises on a session store outage.
    """
    return resolve_current_user(request, db)


def _require_active(user: User | None) -> User:
    """Validate user is authenticated and active. Raises 401/403."""
    if user is None:
        raise HTTPException(401, "Authentication required. Please log in.")
    if user.status == UserStatus.PENDING:
        raise HTTPException(403, "Your account is pending approval.")
    if user.status == UserStatus.DISABLED:
        raise HTTPException(403, "Your account is disabled.")
    return user


def get_active_user(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active (ACTIVE status) user. Raises 401/403."""
    return _require_active(user)


def _require_user_with_permission(user: User | None, permission: Permission) -> User:
    """Validate user is authenticated and has permission. Raises 401/403."""
    user = _require_active(user)
    if not has_permission(user, permission):
        raise HTTPException(403, "You don't have permission to perform this action.")
    return user


def require_permission(
    permission: Permission,
) -> Callable[..., User]:
    """Require a specific permission for the endpoint."""

    def checker(
        user: User | None = Depends(get_current_user_optional),
    ) -> User:
        return _require_user_with_permission(user, permission)

    return checker


AccessLevel = Literal["read", "modify"]


@dataclass
class Authorized[T]:
    """Bundle of a resource, the authenticated user, and how they reached it.

    ``access`` carries a real resolution for a project, a network and a report
    (each resolved by their own project's role); a run still authorizes through
    the ownership/visibility ladder below until Task 4, so it leaves ``access``
    at its no-role default.
    """

    model: T
    user: User
    access: Access = field(default_factory=lambda: Access(role=None, via_admin=False))


def load_run(db: Session, run_id: UUID) -> Run | None:
    """A run with everything RunResponse serializes, in one query.

    Shared with the admin routes, which authorize differently but need the same
    row and the same eager loads.
    """
    return (
        db.scalars(
            select(Run)
            .options(
                joinedload(Run.owner),
                joinedload(Run.backend),
                joinedload(Run.networks),
                joinedload(Run.project),
                selectinload(Run.jobs),
            )
            .where(Run.id == run_id)
        )
        .unique()
        .first()
    )


# Bridge (Task 4 cuts runs over to project roles too): the plain
# ownership/visibility ladder permissions.py used to carry for every
# ``ProjectScoped`` resource, narrowed to the one type that still needs it.


def _run_visible(user: User, run: Run) -> bool:
    return (
        run.effective_visibility == Visibility.PUBLIC
        or run.user_id == user.id
        or is_admin(user)
    )


def _run_modifiable(user: User, run: Run) -> bool:
    return run.user_id == user.id or is_admin(user)


def _authorize_run(
    db: Session,
    user: User | None,
    run_id: UUID,
    *,
    access: AccessLevel,
) -> Authorized[Run]:
    """The one authenticate->load->access ladder ``require_run`` runs.

    No permission step: any active user may reach a run dependency, and
    ownership/visibility decides from there. 404 on both a missing row and a
    refused one, so a probe cannot tell them apart.
    """
    access_check = _run_visible if access == "read" else _run_modifiable

    user = _require_active(user)
    run = load_run(db, run_id)
    if not run or not access_check(user, run):
        raise HTTPException(404, "Run not found")
    return Authorized(model=run, user=user)


def require_run(
    access: AccessLevel = "read",
) -> Callable[..., Authorized[Run]]:
    """Authenticate, fetch run, check access."""

    def _dep(
        run_id: UUID = Path(..., description="Run UUID"),
        db: Session = Depends(get_db),
        user: User | None = Depends(get_current_user_optional),
    ) -> Authorized[Run]:
        return _authorize_run(db, user, run_id, access=access)

    return _dep


def load_project(db: Session, project_id: UUID) -> Project | None:
    """A project by id, with its membership rows eager-loaded for policy checks."""
    return db.scalars(
        select(Project)
        .options(selectinload(Project.members))
        .where(Project.id == project_id)
    ).first()


def audit_admin_override(user: User, project: Project, action: str) -> None:
    """Log an admin resolving access to a project through the admin capability
    alone, with no membership row of their own on it."""
    logger.info(
        "Admin override",
        extra={
            "admin_id": str(user.id),
            "project_id": str(project.id),
            "action": action,
        },
    )


def resolve_access(
    user: User,
    project: Project | None,
    minimum: ProjectRole,
    *,
    not_found: str,
    request: Request,
) -> Access:
    """The project ladder every project-scoped route dependency shares.

    404 when the project does not exist or the caller holds no role at all on
    it, so a refused project cannot be told apart from a missing one. 403 once
    a role exists but ranks below ``minimum``. An admin who resolved access
    purely through the admin capability (no membership row) is audited, unless
    this is a plain read of a project already open to everyone.
    """
    if project is None:
        raise HTTPException(404, not_found)

    access = effective_role(user, project)
    if access.role is None:
        raise HTTPException(404, not_found)
    if not satisfies(access, minimum):
        raise HTTPException(403, f"You need the {minimum.value} role on this project.")

    if access.via_admin and (request.method != "GET" or not project.instance_visible):
        audit_admin_override(
            user, project, action=f"{request.method} {request.url.path}"
        )

    return access


def require_project(
    minimum: ProjectRole = ProjectRole.VIEWER,
) -> Callable[..., Authorized[Project]]:
    """Authenticate, fetch project, resolve access at ``minimum`` role or above."""

    def _dep(
        request: Request,
        project_id: UUID = Path(..., description="Project UUID"),
        db: Session = Depends(get_db),
        user: User = Depends(get_active_user),
    ) -> Authorized[Project]:
        project = load_project(db, project_id)
        access = resolve_access(
            user, project, minimum, not_found="Project not found", request=request
        )
        # resolve_access raises above whenever project is None, so it is
        # narrowed to Project by the time it is bundled below.
        return Authorized(model=cast("Project", project), user=user, access=access)

    return _dep


def resolve_owner_project(
    db: Session,
    user: User,
    project_id: UUID | None,
    minimum: ProjectRole,
    *,
    request: Request,
) -> Project:
    """The project an optional body field names, defaulting to the caller's own.

    For routes whose project attachment is a body field rather than a path
    parameter (uploading, registering a network): an absent ``project_id``
    lands in the caller's personal project — always at least an EDITOR there,
    so no further check is needed — an explicit one goes through the same
    ladder ``require_project`` uses.
    """
    if project_id is None:
        return ensure_personal_project(db, user)
    project = load_project(db, project_id)
    resolve_access(
        user, project, minimum, not_found="Project not found", request=request
    )
    return cast("Project", project)


def load_network(db: Session, network_id: UUID) -> Network | None:
    """A network with its owner and its project's membership rows loaded."""
    return db.scalars(
        select(Network)
        .options(
            joinedload(Network.owner),
            joinedload(Network.project).selectinload(Project.members),
        )
        .where(Network.id == network_id)
    ).first()


def require_network(
    minimum: ProjectRole = ProjectRole.VIEWER,
) -> Callable[..., Authorized[Network]]:
    """Authenticate, fetch network, resolve access on its project.

    404 on both a missing network and one whose project the caller holds no
    role on, so a probe cannot tell them apart.
    """

    def _dep(
        request: Request,
        network_id: UUID = Path(..., description="Network UUID"),
        db: Session = Depends(get_db),
        user: User = Depends(get_active_user),
    ) -> Authorized[Network]:
        network = load_network(db, network_id)
        if network is None:
            raise HTTPException(404, "Network not found")
        access = resolve_access(
            user,
            network.project,
            minimum,
            not_found="Network not found",
            request=request,
        )
        return Authorized(model=network, user=user, access=access)

    return _dep


def load_networks(
    db: Session,
    network_ids: list[str],
    user: User,
) -> list[Network]:
    """Load networks by id, checking VIEWER on each one's project.

    Raises 404 if any id is malformed, missing, or the caller lacks a role on
    its project. A plain helper, not a dependency factory: the ids come from a
    request body, not the path, so routes call it directly rather than
    declaring it.
    """
    # SQLite's Uuid bind processor expects uuid.UUID, not str.
    try:
        uuids = [UUID(nid) for nid in network_ids]
    except ValueError as e:
        raise HTTPException(404, "One or more networks not found") from e

    networks = list(
        db.scalars(
            select(Network)
            .options(joinedload(Network.project).selectinload(Project.members))
            .where(Network.id.in_(uuids))
        ).all()
    )

    if len(networks) != len(network_ids):
        raise HTTPException(404, "One or more networks not found")

    for network in networks:
        if not satisfies(effective_role(user, network.project), ProjectRole.VIEWER):
            raise HTTPException(404, "One or more networks not found")

    return networks


def load_report(db: Session, report_id: UUID) -> Report | None:
    """A report with its owner, its project's membership rows, and its networks."""
    return (
        db.scalars(
            select(Report)
            .options(
                joinedload(Report.owner),
                joinedload(Report.project).selectinload(Project.members),
                joinedload(Report.networks),
            )
            .where(Report.id == report_id)
        )
        .unique()
        .first()
    )


def require_report(
    minimum: ProjectRole = ProjectRole.VIEWER,
) -> Callable[..., Authorized[Report]]:
    """Authenticate, fetch report, resolve access on its project.

    A report always lives in a project (``ReportCreate.project_id`` is
    required), so its role follows that project's alone rather than the
    networks it references.
    """

    def _dep(
        request: Request,
        report_id: UUID = Path(..., description="Report UUID"),
        db: Session = Depends(get_db),
        user: User = Depends(get_active_user),
    ) -> Authorized[Report]:
        report = load_report(db, report_id)
        if report is None:
            raise HTTPException(404, "Report not found")
        access = resolve_access(
            user, report.project, minimum, not_found="Report not found", request=request
        )
        return Authorized(model=report, user=user, access=access)

    return _dep


class Unset(enum.Enum):
    """Sentinel for an absent request field, distinct from an explicit null."""

    UNSET = "unset"


UNSET = Unset.UNSET


class HasProjectId(Protocol):
    """An update body carrying an optional project assignment.

    ``model_fields_set`` is what separates an omitted field from an explicit
    null, so it is part of the shape rather than an implementation detail.
    Still used by the run and agent-session update bodies, which have not (yet)
    moved to a project-role ladder of their own.
    """

    # Read-only members, so a pydantic model's plain attributes satisfy them.
    @property
    def project_id(self) -> UUID | None: ...

    @property
    def model_fields_set(self) -> set[str]: ...


def resolve_project_assignment(
    db: Session, user: User, owner_id: UUID, body: HasProjectId
) -> UUID | Unset | None:
    """The project a resource update should move to. UNSET when left untouched.

    An absent ``project_id`` means the caller said nothing about attachment, an
    explicit null detaches, and an id attaches. Either way it is the owner's
    call alone, so a manage_all admin editing someone else's row can neither
    file it under their own project nor detach it, since both change which
    project decides the row's effective visibility. Attaching further requires a
    project the caller owns. Anything else is a 404, matching how a refused
    project reads elsewhere.
    """
    if "project_id" not in body.model_fields_set:
        return UNSET
    if owner_id != user.id:
        raise HTTPException(404, "Project not found")
    project_id = body.project_id
    if project_id is None:
        return None
    project = load_project(db, project_id)
    if project is None or project.user_id != owner_id:
        raise HTTPException(404, "Project not found")
    return project_id


def get_backend(
    permission: Permission,
) -> Callable[..., SnakedispatchBackend]:
    """Fetch a backend by ID for a caller holding `permission`. 404 if missing.

    The permission is checked here, not left to a sibling route dependency, so a
    caller without it cannot tell an existing backend from a missing one by
    whether the request 404s ahead of a 403.
    """

    def _dep(
        backend_id: UUID = Path(..., description="Backend UUID"),
        db: Session = Depends(get_db),
        actor: User | None = Depends(get_current_user_optional),
    ) -> SnakedispatchBackend:
        _require_user_with_permission(actor, permission)
        backend = db.get(SnakedispatchBackend, backend_id)
        if not backend:
            raise HTTPException(404, "Backend not found")
        return backend

    return _dep


def get_user(
    permission: Permission,
) -> Callable[..., User]:
    """Fetch a user by ID for a caller holding `permission`. 404 if missing.

    Same explicit, order-independent authorization as get_backend.
    """

    def _dep(
        user_id: UUID = Path(..., description="User UUID"),
        db: Session = Depends(get_db),
        actor: User | None = Depends(get_current_user_optional),
    ) -> User:
        _require_user_with_permission(actor, permission)
        user = db.get(User, user_id)
        if not user:
            raise HTTPException(404, "User not found")
        return user

    return _dep


__all__ = [
    "UNSET",
    "Authorized",
    "audit_admin_override",
    "get_active_user",
    "get_backend",
    "get_backend_registry",
    "get_current_user_optional",
    "get_db",
    "get_turn_registry",
    "get_user",
    "load_networks",
    "load_project",
    "require_network",
    "require_permission",
    "require_project",
    "require_report",
    "require_run",
    "resolve_access",
    "resolve_owner_project",
    "resolve_project_assignment",
]
