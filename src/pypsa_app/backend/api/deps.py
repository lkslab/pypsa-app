"""FastAPI dependencies"""

import enum
import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from fastapi import Depends, HTTPException, Path, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Network,
    Permission,
    Project,
    Report,
    Run,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.permissions import (
    RESOURCE_PERMS,
    can_access,
    can_modify,
    effective_visibility_clause,
    has_permission,
    join_project,
)

logger = logging.getLogger(__name__)


def get_db() -> Generator[Session]:
    """FastAPI dependency for database sessions"""
    db = new_session()
    try:
        yield db
    finally:
        db.close()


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
    if user.role == UserRole.PENDING:
        raise HTTPException(403, "Your account is pending approval.")
    return user


def get_active_user(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active (non PENDING) user. Raises 401/403."""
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
    """Bundle of a resource and the authenticated user who accessed it."""

    model: T
    user: User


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
            )
            .where(Run.job_id == run_id)
        )
        .unique()
        .first()
    )


def load_network(db: Session, network_id: UUID) -> Network | None:
    """A network with its owner and project loaded. Shared with the admin routes."""
    return db.scalars(
        select(Network)
        .options(joinedload(Network.owner), joinedload(Network.project))
        .where(Network.id == network_id)
    ).first()


def load_project(db: Session, project_id: UUID) -> Project | None:
    """A project by id. Nothing to eager load, the response is flat."""
    return db.get(Project, project_id)


def _authorize_resource[T: Network | Run | Project](
    db: Session,
    user: User | None,
    resource_id: UUID,
    *,
    model_type: type[T],
    loader: Callable[[Session, UUID], T | None],
    access: AccessLevel,
    not_found: str,
) -> Authorized[T]:
    """The one authenticate->permission->load->access ladder require_* share.

    404 on both a missing row and a refused one, so a probe cannot tell them apart.
    """
    perms = RESOURCE_PERMS[model_type]
    permission = perms.view if access == "read" else perms.modify
    access_check = can_access if access == "read" else can_modify

    user = _require_user_with_permission(user, permission)
    resource = loader(db, resource_id)
    if not resource or not access_check(user, resource):
        raise HTTPException(404, not_found)
    return Authorized(model=resource, user=user)


def require_run(
    access: AccessLevel = "read",
) -> Callable[..., Authorized[Run]]:
    """Authenticate, check permission, fetch run, check access."""

    def _dep(
        run_id: UUID = Path(..., description="Run UUID"),
        db: Session = Depends(get_db),
        user: User | None = Depends(get_current_user_optional),
    ) -> Authorized[Run]:
        return _authorize_resource(
            db,
            user,
            run_id,
            model_type=Run,
            loader=load_run,
            access=access,
            not_found="Run not found",
        )

    return _dep


def require_network(
    access: AccessLevel = "read",
) -> Callable[..., Authorized[Network]]:
    """Authenticate, check permission, fetch network, check access."""

    def _dep(
        network_id: UUID = Path(..., description="Network UUID"),
        db: Session = Depends(get_db),
        user: User | None = Depends(get_current_user_optional),
    ) -> Authorized[Network]:
        return _authorize_resource(
            db,
            user,
            network_id,
            model_type=Network,
            loader=load_network,
            access=access,
            not_found="Network not found",
        )

    return _dep


def require_project(
    access: AccessLevel = "read",
) -> Callable[..., Authorized[Project]]:
    """Authenticate, check permission, fetch project, check access."""

    def _dep(
        project_id: UUID = Path(..., description="Project UUID"),
        db: Session = Depends(get_db),
        user: User | None = Depends(get_current_user_optional),
    ) -> Authorized[Project]:
        return _authorize_resource(
            db,
            user,
            project_id,
            model_type=Project,
            loader=load_project,
            access=access,
            not_found="Project not found",
        )

    return _dep


class Unset(enum.Enum):
    """Sentinel for an absent request field, distinct from an explicit null."""

    UNSET = "unset"


UNSET = Unset.UNSET


class HasProjectId(Protocol):
    """An update body carrying an optional project assignment.

    ``model_fields_set`` is what separates an omitted field from an explicit
    null, so it is part of the shape rather than an implementation detail.
    """

    # Read-only members, so a pydantic model's plain attributes satisfy them.
    @property
    def project_id(self) -> UUID | None: ...

    @property
    def model_fields_set(self) -> set[str]: ...


def resolve_project_assignment(
    db: Session, user: User, owner_id: UUID, body: HasProjectId
) -> UUID | None | Unset:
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


def load_report(db: Session, report_id: UUID) -> Report | None:
    """A report with its owner, its project and the networks it references."""
    return (
        db.scalars(
            select(Report)
            .options(
                joinedload(Report.owner),
                joinedload(Report.project),
                joinedload(Report.networks),
            )
            .where(Report.id == report_id)
        )
        .unique()
        .first()
    )


def can_read_report(user: User, report: Report) -> bool:
    """Reading a report follows the networks it is about, all of them.

    So a public network keeps its reports visible, and a report that reaches into
    a network the caller cannot see does not leak it back through the report.
    A report with no networks has nothing to follow, so it stays with its owner.
    In a project the project decides instead, and detaching restores the rule.
    """
    if report.project_id is not None and report.project is not None:
        return (
            report.project.visibility == Visibility.PUBLIC
            or report.user_id == user.id
            or has_permission(user, RESOURCE_PERMS[Network].manage_all)
        )
    if not report.networks:
        return report.user_id == user.id or has_permission(
            user, RESOURCE_PERMS[Network].manage_all
        )
    return all(can_access(user, network) for network in report.networks)


def require_report(
    access: AccessLevel = "read",
) -> Callable[..., Authorized[Report]]:
    """Authenticate, fetch report, check access. 404 on both miss and refusal.

    Reads follow the referenced networks; writes are the owner's alone (or
    anyone holding networks:manage_all), since a report is authored, not shared.
    """
    perms = RESOURCE_PERMS[Network]
    permission = perms.view if access == "read" else perms.modify

    def _dep(
        report_id: UUID = Path(..., description="Report UUID"),
        db: Session = Depends(get_db),
        user: User | None = Depends(get_current_user_optional),
    ) -> Authorized[Report]:
        user = _require_user_with_permission(user, permission)

        report = load_report(db, report_id)
        if report is None:
            raise HTTPException(404, "Report not found")

        allowed = (
            can_read_report(user, report)
            if access == "read"
            else report.user_id == user.id or has_permission(user, perms.manage_all)
        )
        if not allowed:
            raise HTTPException(404, "Report not found")

        return Authorized(model=report, user=user)

    return _dep


def require_public_run(
    run_id: UUID = Path(..., description="Run UUID"),
    db: Session = Depends(get_db),
) -> Run:
    """Fetch a public run by UUID. No auth required.

    Returns 404 for missing or private runs.
    """
    query = join_project(
        select(Run).options(
            joinedload(Run.owner),
            joinedload(Run.backend),
            joinedload(Run.networks),
            joinedload(Run.project),
        ),
        Run,
    ).where(Run.job_id == run_id, effective_visibility_clause(Run))
    run = db.scalars(query).unique().first()
    if not run:
        raise HTTPException(404, "Run not found")
    return run


def load_networks(
    db: Session,
    network_ids: list[str],
    user: User | None = None,
) -> list[Network]:
    """Load networks by id, checking access. Raises 404 if any miss or refuse.

    A plain helper, not a dependency factory: the ids come from a request body,
    not the path, so routes call it directly rather than declaring it.
    """
    # SQLite's Uuid bind processor expects uuid.UUID, not str.
    try:
        uuids = [UUID(nid) for nid in network_ids]
    except ValueError as e:
        raise HTTPException(404, "One or more networks not found") from e

    networks = list(
        db.scalars(
            select(Network)
            .options(joinedload(Network.project))
            .where(Network.id.in_(uuids))
        ).all()
    )

    if len(networks) != len(network_ids):
        raise HTTPException(404, "One or more networks not found")

    if user is not None:
        for network in networks:
            if not can_access(user, network):
                raise HTTPException(404, "One or more networks not found")

    return networks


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
    "get_active_user",
    "get_backend",
    "get_current_user_optional",
    "get_db",
    "get_user",
    "load_networks",
    "require_network",
    "require_permission",
    "require_project",
    "require_public_run",
    "require_report",
    "require_run",
    "resolve_project_assignment",
]
