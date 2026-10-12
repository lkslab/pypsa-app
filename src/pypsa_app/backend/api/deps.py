"""FastAPI dependencies"""

from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, HTTPException, Path, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from pypsa_app.backend.audit import admin_override
from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.auth.credentials import (
    ScopedCredential,
    request_credential_scope,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    Chart,
    ComputeBackendRow,
    Network,
    Permission,
    Project,
    ProjectRole,
    Report,
    Run,
    User,
    UserStatus,
)
from pypsa_app.backend.permissions import has_permission
from pypsa_app.backend.policy import Access, effective_role, satisfies
from pypsa_app.backend.services.agent.turn_log import TurnLog
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import settings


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


def get_turn_log(request: Request) -> TurnLog:
    """The turn log, set on ``app.state`` by ``create_app``."""
    log: TurnLog = request.app.state.turn_log
    return log


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Return the authenticated user, or None when there is no valid identity.

    Passes through the 503 resolve_current_user raises on a session store outage.
    """
    return resolve_current_user(request, db)


def credential_scope(
    request: Request,
    _user: Annotated[User | None, Depends(get_current_user_optional)],
) -> UUID | None:
    """The credential's project id, or None for a cookie or auth-disabled caller.

    Depends on identity resolution so the credential is on the request by the
    time it is read, whatever order the route's other dependencies run in.
    """
    return request_credential_scope(request)


def require_turn_credential(
    request: Request,
    message_id: UUID,
    _user: Annotated[User | None, Depends(get_current_user_optional)],
) -> ScopedCredential:
    """403 unless the caller holds a scoped credential minted for this turn.

    A cookie or auth-disabled caller carries none and is refused too.
    """
    credential: ScopedCredential | None = getattr(request.state, "credential", None)
    if (
        credential is None
        or credential.kind != "turn"
        or credential.job_id != message_id
    ):
        raise HTTPException(403, "This route needs the credential of its own turn")
    return credential


def require_report_run_credential(
    request: Request,
    run_id: UUID,
    _user: Annotated[User | None, Depends(get_current_user_optional)],
) -> ScopedCredential:
    """403 unless the caller holds a report-run credential minted for this run."""
    credential: ScopedCredential | None = getattr(request.state, "credential", None)
    if (
        credential is None
        or credential.kind != "report_run"
        or credential.job_id != run_id
    ):
        raise HTTPException(
            403, "This route needs the credential of its own report run"
        )
    return credential


def _refuse_unmarked_route(request: Request) -> None:
    """403 a scoped credential on a route without the opt-in marker."""
    if getattr(request.state, "credential", None) is None:
        return
    route = request.scope.get("route")
    extra = getattr(route, "openapi_extra", None) or {}
    credential: ScopedCredential = request.state.credential
    if extra.get("x-scoped-credential") != credential.kind:
        raise HTTPException(
            403,
            "This credential is scoped to one project and cannot call this route",
        )


def get_unscoped_user_optional(
    request: Request,
    user: User | None = Depends(get_current_user_optional),
) -> User | None:
    """`get_current_user_optional` for a route that never honors a scoped
    credential."""
    _refuse_unmarked_route(request)
    return user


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
    request: Request,
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active (ACTIVE status) user. Raises 401/403."""
    _refuse_unmarked_route(request)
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
        request: Request,
        user: User | None = Depends(get_current_user_optional),
    ) -> User:
        _refuse_unmarked_route(request)
        return _require_user_with_permission(user, permission)

    return checker


@dataclass
class Authorized[T]:
    """Bundle of a resource, the authenticated user, and how they reached it."""

    model: T
    user: User
    access: Access = field(default_factory=lambda: Access(role=None, via_admin=False))


def load_project(db: Session, project_id: UUID) -> Project | None:
    """A project by id, with its membership rows eager-loaded for policy checks."""
    return db.scalars(
        select(Project)
        .options(selectinload(Project.members))
        .where(Project.id == project_id)
    ).first()


def audit_admin_override(user: User, project: Project, action: str) -> None:
    """Log an admin resolving access to a project through the admin capability
    alone, with no membership row of their own on it.

    Delegates to the dedicated audit logger (``pypsa_app.backend.audit``)
    rather than logging here, so this and every other admin-override call
    site land in the same stream as membership events.
    """
    admin_override(user, project, action)


def resolve_access(
    user: User,
    project: Project | None,
    minimum: ProjectRole,
    *,
    not_found: str,
    request: Request,
) -> Access:
    """The project ladder every project-scoped route dependency shares.

    404 when the caller holds no role at all on the project, so a refused
    project cannot be told apart from a missing one. An admin who resolved
    access purely through the admin capability is audited, unless the request
    is a plain read of a project already open to everyone.
    """
    if project is None:
        raise HTTPException(404, not_found)

    instance_visible_enabled = settings.sharing_instance_visible_enabled
    access = effective_role(
        user,
        project,
        instance_visible_enabled=instance_visible_enabled,
        scope=request_credential_scope(request),
    )
    if access.role is None:
        raise HTTPException(404, not_found)
    if not satisfies(access, minimum):
        raise HTTPException(403, f"You need the {minimum.value} role on this project.")

    # The GET exemption below only holds while the setting is on: with it off,
    # effective_role granted no implicit viewer, so an admin's read is a
    # genuine override on a project nobody else can see, not a plain read of
    # something already open to everyone.
    project_open_to_everyone = instance_visible_enabled and project.instance_visible
    if access.via_admin and (request.method != "GET" or not project_open_to_everyone):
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
        # resolve_access already raised if project were None, so the cast is safe.
        return Authorized(model=cast("Project", project), user=user, access=access)

    return _dep


def resolve_body_project(
    db: Session,
    user: User,
    project_id: UUID,
    minimum: ProjectRole,
    *,
    request: Request,
) -> Project:
    """The project a required body field names, through the same ladder
    ``require_project`` uses for a path-bound one.
    """
    project = load_project(db, project_id)
    resolve_access(
        user, project, minimum, not_found="Project not found", request=request
    )
    return cast("Project", project)


def load_network(db: Session, network_id: UUID) -> Network | None:
    """A network with its project's membership rows loaded."""
    return db.scalars(
        select(Network)
        .options(joinedload(Network.project).selectinload(Project.members))
        .where(Network.id == network_id)
    ).first()


def get_network_or_404(db: Session, network_id: UUID) -> Network:
    """`load_network`, or a 404 for an unknown id."""
    network = load_network(db, network_id)
    if network is None:
        msg = "Network not found"
        raise NotFoundError(msg)
    return network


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
        network = get_network_or_404(db, network_id)
        access = resolve_access(
            user,
            network.project,
            minimum,
            not_found="Network not found",
            request=request,
        )
        return Authorized(model=network, user=user, access=access)

    return _dep


def viewable_network(
    db: Session, user: User, network_id: UUID, *, scope: UUID | None = None
) -> Network | None:
    """`network_id`'s row when `user` holds any role on its project, else `None`.

    A trimmed `require_network`: no `Request`/audit-override machinery, and it
    never raises - a missing network and one the caller is refused come back
    identically as `None`, so a route calling it directly (`network_id`
    usually comes from a request body here, not the path, so there is no
    `Path`-bound dependency to hang this off) turns either into the same 404.
    A `scope` (a scoped credential's project) hides every other project's
    networks the same way.
    """
    network = load_network(db, network_id)
    if network is None:
        return None
    access = effective_role(
        user,
        network.project,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
        scope=scope,
    )
    if access.role is None:
        return None
    return network


def get_viewable_network_or_404(
    db: Session, user: User, network_id: UUID, *, scope: UUID | None = None
) -> Network:
    """`viewable_network`, or the same 404 whether it is missing or not the
    caller's."""
    network = viewable_network(db, user, network_id, scope=scope)
    if network is None:
        msg = "Network not found"
        raise NotFoundError(msg)
    return network


def load_networks(
    db: Session,
    network_ids: list[str],
    user: User,
    *,
    scope: UUID | None = None,
) -> list[Network]:
    """Load networks by id, checking VIEWER on each one's project.

    Returned in the order of `network_ids`. Raises 404 if any id is malformed,
    missing, or the caller lacks a role on its project. A plain helper, not a
    dependency factory: the ids come from a request body, not the path, so
    routes call it directly rather than declaring it.
    """
    # SQLite's Uuid bind processor expects uuid.UUID, not str.
    try:
        uuids = [UUID(nid) for nid in network_ids]
    except ValueError as e:
        raise HTTPException(404, "One or more networks not found") from e

    by_id = {
        network.id: network
        for network in db.scalars(
            select(Network)
            .options(joinedload(Network.project).selectinload(Project.members))
            .where(Network.id.in_(uuids))
        ).all()
    }

    if not all(uuid in by_id for uuid in uuids):
        raise HTTPException(404, "One or more networks not found")
    networks = [by_id[uuid] for uuid in uuids]

    for network in networks:
        access = effective_role(
            user,
            network.project,
            instance_visible_enabled=settings.sharing_instance_visible_enabled,
            scope=scope,
        )
        if not satisfies(access, ProjectRole.VIEWER):
            raise HTTPException(404, "One or more networks not found")

    return networks


def load_report(db: Session, report_id: UUID) -> Report | None:
    """A report with its project's membership rows."""
    return (
        db.scalars(
            select(Report)
            .options(joinedload(Report.project).selectinload(Project.members))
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


def load_chart(db: Session, chart_id: UUID) -> Chart | None:
    """A chart with its project's membership rows."""
    return (
        db.scalars(
            select(Chart)
            .options(joinedload(Chart.project).selectinload(Project.members))
            .where(Chart.id == chart_id)
        )
        .unique()
        .first()
    )


def require_chart(
    minimum: ProjectRole = ProjectRole.VIEWER,
) -> Callable[..., Authorized[Chart]]:
    """Authenticate, fetch chart, resolve access on its project.

    404 on both a missing chart and one whose project the caller holds no role
    on, so a probe cannot tell them apart.
    """

    def _dep(
        request: Request,
        chart_id: UUID = Path(..., description="Chart UUID"),
        db: Session = Depends(get_db),
        user: User = Depends(get_active_user),
    ) -> Authorized[Chart]:
        chart = load_chart(db, chart_id)
        if chart is None:
            raise HTTPException(404, "Chart not found")
        access = resolve_access(
            user, chart.project, minimum, not_found="Chart not found", request=request
        )
        return Authorized(model=chart, user=user, access=access)

    return _dep


def load_run(db: Session, run_id: UUID) -> Run | None:
    """A run with everything RunResponse serializes, in one query.

    Shared with the admin routes, which authorize differently but need the same
    row and the same eager loads. ``Project.members`` is loaded alongside it so
    ``effective_role`` never triggers a second query for the run's own role.
    """
    return (
        db.scalars(
            select(Run)
            .options(
                joinedload(Run.backend),
                joinedload(Run.networks),
                joinedload(Run.project).selectinload(Project.members),
                selectinload(Run.jobs),
            )
            .where(Run.id == run_id)
        )
        .unique()
        .first()
    )


def get_run_or_404(db: Session, run_id: UUID) -> Run:
    """`load_run`, or a 404 for an unknown id."""
    run = load_run(db, run_id)
    if run is None:
        msg = "Run not found"
        raise NotFoundError(msg)
    return run


def require_run(
    minimum: ProjectRole = ProjectRole.VIEWER,
) -> Callable[..., Authorized[Run]]:
    """Authenticate, fetch run, resolve access on its project.

    A run always lives in a project (``Run.project_id`` is NOT NULL), so its
    role follows that project's alone. 404 on both a missing run and one whose
    project the caller holds no role on, so a probe cannot tell them apart.
    """

    def _dep(
        request: Request,
        run_id: UUID = Path(..., description="Run UUID"),
        db: Session = Depends(get_db),
        user: User = Depends(get_active_user),
    ) -> Authorized[Run]:
        run = get_run_or_404(db, run_id)
        access = resolve_access(
            user, run.project, minimum, not_found="Run not found", request=request
        )
        return Authorized(model=run, user=user, access=access)

    return _dep


def get_backend(
    permission: Permission,
) -> Callable[..., ComputeBackendRow]:
    """Fetch a backend by ID for a caller holding `permission`. 404 if missing.

    The permission is checked here, not left to a sibling route dependency, so a
    caller without it cannot tell an existing backend from a missing one by
    whether the request 404s ahead of a 403.
    """

    def _dep(
        backend_id: UUID = Path(..., description="Backend UUID"),
        db: Session = Depends(get_db),
        actor: User | None = Depends(get_unscoped_user_optional),
    ) -> ComputeBackendRow:
        _require_user_with_permission(actor, permission)
        backend = db.get(ComputeBackendRow, backend_id)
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
        actor: User | None = Depends(get_unscoped_user_optional),
    ) -> User:
        _require_user_with_permission(actor, permission)
        user = db.get(User, user_id)
        if not user:
            raise HTTPException(404, "User not found")
        return user

    return _dep


__all__ = [
    "Authorized",
    "audit_admin_override",
    "get_active_user",
    "get_backend",
    "get_backend_registry",
    "get_current_user_optional",
    "get_db",
    "get_unscoped_user_optional",
    "get_user",
    "load_networks",
    "load_project",
    "require_network",
    "require_permission",
    "require_project",
    "require_report",
    "require_run",
    "resolve_access",
    "resolve_body_project",
    "viewable_network",
]
