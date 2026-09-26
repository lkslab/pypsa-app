"""Project listing, creation and the cascade that empties one on delete."""

from __future__ import annotations

import contextlib
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.orm import joinedload, selectinload
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.audit import audit_event
from pypsa_app.backend.errors import DomainError, SharingDisabledError
from pypsa_app.backend.filters import FieldMap, apply_filter_to_query
from pypsa_app.backend.models import (
    AgentSession,
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    Run,
    User,
)
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.policy import Access, effective_role, visible_projects_clause
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.project import (
    AdminProjectListResponse,
    AdminProjectResponse,
    ProjectListMeta,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdate,
)
from pypsa_app.backend.services.agent.session import delete_agent_session
from pypsa_app.backend.services.networks.queries import delete_network_and_record
from pypsa_app.backend.services.projects.workdir import (
    delete_project_dir,
    delete_report_file,
    delete_report_outputs,
    ensure_app_dir,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy import CursorResult, ScalarSelect, Select
    from sqlalchemy.orm import InstrumentedAttribute, Session

    from pypsa_app.backend.services.report_runs import ReportRunRegistry
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)


class PersonalProjectError(DomainError):
    """Raised when a personal project is asked to rename or delete.

    A personal project cascades away with the account, so there is nothing
    for the caller to rename or remove separately.
    """

    status_code = 409

    def __init__(self) -> None:
        super().__init__("The personal project cannot be deleted or renamed")


@dataclass(frozen=True)
class ProjectContents:
    """The rows a project holds, in delete order except that runs go last."""

    networks: list[Network]
    runs: list[Run]
    reports: list[Report]
    sessions: list[AgentSession]


def project_contents(
    db: Session, project: Project, *, include_subagents: bool = True
) -> ProjectContents:
    """Everything attached to a project, in one place.

    The contents endpoint reports it and the cascade deletes it, so both read
    the same definition of what belongs to a project. Runs and reports come
    back newest first, like networks already do, so the caller's newest-N
    caps need no re-sorting. ``include_subagents=False`` hides subagent child
    sessions from the endpoint, while the cascade keeps the default so those
    rows still get deleted.
    """
    sessions_query = select(AgentSession).where(AgentSession.project_id == project.id)
    if not include_subagents:
        sessions_query = sessions_query.where(AgentSession.parent_message_id.is_(None))
    return ProjectContents(
        networks=list(
            db.scalars(
                select(Network)
                .where(Network.project_id == project.id)
                .order_by(Network.created_at.desc())
            ).all()
        ),
        runs=list(
            db.scalars(
                select(Run)
                .where(Run.project_id == project.id)
                .order_by(Run.created_at.desc())
            ).all()
        ),
        reports=list(
            db.scalars(
                select(Report)
                .where(Report.project_id == project.id)
                .order_by(Report.created_at.desc())
            ).all()
        ),
        sessions=list(db.scalars(sessions_query).all()),
    )


def _delete_project_contents_sync(
    project: Project,
    db: Session,
    registry: BackendRegistry,
    contents: ProjectContents,
) -> None:
    """The cascade's synchronous remainder: every network, then each report's
    file and row, then sessions and runs, then the workdir tree and the
    project row itself.

    Runs entirely off the event loop -- `delete_project_cascade` reaches this
    through `run_in_threadpool` -- since it can carry a Prefect cancel that
    blocks a thread pool for its own result
    (`runs.control._cancel_prefect_run_blocking`), launcher HTTP round trips,
    and a multi-GB `shutil.rmtree` of a provisioned project's workdir, any of
    which would otherwise freeze the whole API process for the request's
    duration. Every affected report's lock is held by the async caller for
    this whole call (see `delete_project_cascade`), so touching a report's row
    and files here never races a `start_run` queued behind it. Runs go last
    because deleting one talks to the backend, and a network's source_run_id
    is SET NULL anyway, so nothing here depends on the order.
    """
    for network in contents.networks:
        delete_network_and_record(network, db)
    for report in contents.reports:
        # Even for a registered directory, whose own tree `delete_project_dir`
        # never touches: a report's file (and its run sidecar) live in the
        # app-owned `.pypsa-app/` regardless, and would otherwise outlive its
        # row.
        delete_report_file(project, report.id)
        delete_report_outputs(project, report.id)
        db.delete(report)
    db.commit()
    for session in contents.sessions:
        delete_agent_session(session, db)
    for run in contents.runs:
        control.delete_run(db, run, registry)

    # Before the row goes, since resolving the workdir reads the project.
    delete_project_dir(project)
    db.delete(project)
    db.commit()


async def delete_project_cascade(
    project: Project,
    db: Session,
    registry: BackendRegistry,
    report_run_registry: ReportRunRegistry | None = None,
    *,
    allow_personal: bool = False,
) -> None:
    """Delete a project and everything attached to it.

    Only a report's live cell run gets cancelled here, on the event loop
    (`report_run_registry.cancel`, under the report's own lock). Everything
    else -- every network, report row/file, session and run delete, the
    Prefect cancel a run's own delete can block on, launcher HTTP calls, and
    the workdir's `shutil.rmtree` -- runs off it, in one `run_in_threadpool`
    call (`_delete_project_contents_sync`), so a single project delete can
    never freeze the whole API process the way running that on the event loop
    directly would.

    A personal project refuses unless ``allow_personal`` is set: it cascades
    away with the account (``users_service.delete_user``), never on its own.

    ``report_run_registry`` is optional: every route that reaches this passes
    its process-wide registry, so each report's live cell run is cancelled
    before its files go (otherwise the run's own task keeps writing into a
    workdir that is being removed, recreating `.pypsa-app/` after
    `delete_project_dir` for a provisioned project). ``None`` only covers a
    caller with no registry of its own to pass (there is none today; a future
    CLI-side delete would be one) -- it skips cancellation and lets the
    synchronous remainder remove each report's files unguarded, same as
    before this parameter existed.

    Every affected report's lock is acquired up front and held for the whole
    call, not just the cancel: a `start_run` queued on the same lock (a
    request racing this delete) would otherwise be free to run between the
    cancel and the report's row/file removal below, scheduling a fresh run
    for a report this call is in the middle of deleting. Holding every lock
    through the synchronous phase (`contextlib.AsyncExitStack`, since
    `run_in_threadpool` itself can't acquire or hold an asyncio lock from its
    worker thread) makes such a request wait until the report is actually
    gone; `start_run` re-checks under its own lock that the report still
    exists before doing anything else, so a queued start that reaches the
    front of the queue after this returns refuses cleanly instead of
    resurrecting the report's files. Locks are acquired in sorted report-id
    order, not `contents.reports`'s own `created_at desc`, so two concurrent
    cascades over an overlapping report set can never deadlock on a tie.

    A cancelled request unwinds the `AsyncExitStack` and releases every lock
    it holds while `_delete_project_contents_sync` keeps running in its
    threadpool -- `run_in_threadpool` has no cancellation hook back into the
    worker thread, so the delete finishes regardless; a queued `start_run` is
    then free to race the tail of a delete no longer holding its lock. Left
    as an accepted edge rather than papering over it with `asyncio.shield`,
    since the caller observes the request as failed either way.
    """
    if project.is_personal and not allow_personal:
        raise PersonalProjectError

    contents = project_contents(db, project)

    async with contextlib.AsyncExitStack() as stack:
        if report_run_registry is not None:
            for report_id in sorted(report.id for report in contents.reports):
                await stack.enter_async_context(report_run_registry.lock(report_id))
                await report_run_registry.cancel(report_id, mark="stopped")
        await run_in_threadpool(
            _delete_project_contents_sync, project, db, registry, contents
        )


def _build_project_field_map() -> FieldMap:
    """No facets yet, filtering happens through the text search in
    ``list_projects_page``."""
    return {}


def list_projects_page(
    db: Session, user: User, filters: FilteredListParams
) -> ProjectListResponse:
    """List the projects visible to ``user``, memberships plus instance-visible ones.

    An admin isn't exempted from this filter, admin access to other projects
    is still resolved through ``require_project``.
    """
    visible_enabled = settings.sharing_instance_visible_enabled
    query = (
        select(Project)
        .options(selectinload(Project.members))
        .where(visible_projects_clause(user, instance_visible_enabled=visible_enabled))
    )

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _build_project_field_map(),
        text_fields=(Project.name,),
    )

    projects_query, total = apply_pagination(
        query,
        Project,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "updated_at", "name"},
    )
    projects = db.scalars(projects_query).all()

    return ProjectListResponse(
        data=[
            project_response(
                p,
                effective_role(user, p, instance_visible_enabled=visible_enabled),
                instance_visible_enabled=visible_enabled,
            )
            for p in projects
        ],
        meta=ProjectListMeta.model_validate(list_meta(total, filters, len(projects))),
    )


def _count_subquery(
    model: type[Network | Run | Report | AgentSession | ProjectMember],
    project_id_col: InstrumentedAttribute[uuid.UUID],
) -> ScalarSelect[int]:
    """A correlated ``COUNT(*)`` of ``model`` rows belonging to the outer project.

    Selected alongside the project row itself, so a page of ``N`` projects
    costs one query for the counts rather than ``N`` extra ones.
    """
    return (
        select(func.count())
        .select_from(model)
        .where(project_id_col == Project.id)
        .correlate(Project)
        .scalar_subquery()
    )


def _project_owners(
    db: Session, project_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[User]]:
    """The OWNER membership rows for ``project_ids``, users eager-loaded.

    One query for the whole page, keyed by project id, rather than one query
    per listed project.
    """
    owners: dict[uuid.UUID, list[User]] = {}
    if not project_ids:
        return owners
    members = db.scalars(
        select(ProjectMember)
        .options(joinedload(ProjectMember.user))
        .where(
            ProjectMember.project_id.in_(project_ids),
            ProjectMember.role == ProjectRole.OWNER,
        )
    ).all()
    for member in members:
        owners.setdefault(member.project_id, []).append(member.user)
    return owners


def list_all_projects_page(
    db: Session, filters: FilteredListParams
) -> AdminProjectListResponse:
    """List every project (admin only), owners and content counts included.

    Unlike ``list_projects_page``, reach here isn't bounded by
    ``visible_projects_clause`` — the route gates this on the
    ``PROJECTS_MANAGE_ALL`` permission instead — and ``instance_visible`` is
    reported raw, the stored value rather than the sharing-aware one a member
    would see.
    """
    query: Select[tuple[Project, int, int, int, int, int]] = select(
        Project,
        _count_subquery(ProjectMember, ProjectMember.project_id).label("member_count"),
        _count_subquery(Network, Network.project_id).label("network_count"),
        _count_subquery(Run, Run.project_id).label("run_count"),
        _count_subquery(Report, Report.project_id).label("report_count"),
        _count_subquery(AgentSession, AgentSession.project_id).label("session_count"),
    )

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _build_project_field_map(),
        text_fields=(Project.name,),
    )

    paged_query, total = apply_pagination(
        query,
        Project,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "updated_at", "name"},
    )
    rows = db.execute(paged_query).all()

    owners_by_project = _project_owners(db, [project.id for project, *_ in rows])

    data = [
        AdminProjectResponse(
            id=project.id,
            name=project.name,
            is_personal=project.is_personal,
            instance_visible=project.instance_visible,
            owners=[
                UserPublicResponse.model_validate(u)
                for u in owners_by_project.get(project.id, [])
            ],
            member_count=members,
            network_count=networks,
            run_count=runs,
            report_count=reports,
            session_count=sessions,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )
        for project, members, networks, runs, reports, sessions in rows
    ]

    return AdminProjectListResponse(
        data=data, meta=ListMeta.model_validate(list_meta(total, filters, len(rows)))
    )


_UNTITLED_PROJECT_RE = re.compile(r"^Untitled project (\d+)$")


def _next_untitled_project_name(db: Session, owner: User) -> str:
    """The lowest-numbered free "Untitled project N" name for ``owner``.

    Scanned over the names of projects ``owner`` holds a membership row on
    (names need no global uniqueness), so a freed number is reused rather than
    always growing past the current max.
    """
    names = db.scalars(
        select(Project.name)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == owner.id)
        # A coarse SQL prefilter, the regex above stays the exact check.
        .where(Project.name.like("Untitled project %"))
    ).all()
    used = {
        int(match.group(1))
        for name in names
        if (match := _UNTITLED_PROJECT_RE.match(name)) is not None
    }
    n = 1
    while n in used:
        n += 1
    return f"Untitled project {n}"


def create_project(
    db: Session,
    *,
    owner: User,
    name: str | None,
    description: str | None,
    is_personal: bool = False,
) -> Project:
    """Create a project and its owner membership row in one commit.

    ``name=None`` assigns the next free "Untitled project N" and marks
    ``name_is_default`` so a later turn-stream step can rename it; any name
    given (including by ``ensure_personal_project`` and
    ``project_registry.register_project_dir``) leaves the flag clear.

    Takes no ``path``, a registered project needs its workflow_url/sha set
    atomically with the row, so ``project_registry.register_project_dir``
    builds its own ``Project`` instead of calling this.

    A provisioned project (``path`` unset) gets its app-owned `.pypsa-app/`
    container the moment the row exists, before any workflow clone, so the
    assistant's session artifacts work with no clone.
    """
    name_is_default = name is None
    resolved_name = name if name is not None else _next_untitled_project_name(db, owner)
    project = Project(
        name=resolved_name,
        description=description,
        is_personal=is_personal,
        name_is_default=name_is_default,
    )
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    if project.path is None:
        ensure_app_dir(project)
    return project


def ensure_personal_project(db: Session, user: User) -> Project:
    """The user's personal project, created on first call. Idempotent.

    Called from every path that can create a user, so every user is
    guaranteed one.
    """
    existing = db.scalar(
        select(Project)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .options(selectinload(Project.members))
        .where(
            ProjectMember.user_id == user.id,
            ProjectMember.role == ProjectRole.OWNER,
            Project.is_personal.is_(True),
        )
    )
    if existing is not None:
        return existing
    return create_project(
        db, owner=user, name="Personal", description=None, is_personal=True
    )


def update_project(
    db: Session,
    project: Project,
    body: ProjectUpdate,
    *,
    actor: User,
    instance_visible_enabled: bool,
) -> Project:
    """Apply a project's editable fields, auditing a visibility flip.

    Presence, not value, decides whether description is touched: an explicit
    null clears it, an absent field leaves what is there, which is why it
    reads ``model_fields_set`` rather than testing for None. Turning
    instance-wide visibility on refuses outright while the instance itself
    has sharing disabled; turning it off never does, and the audit event
    fires only when the flag actually flips, not on a same-value resend.
    """
    if body.name is not None:
        if project.is_personal:
            raise PersonalProjectError
        project.name = body.name
        project.name_is_default = False

    sent = body.model_fields_set
    if "description" in sent:
        project.description = body.description

    visibility_changed = False
    if body.instance_visible is not None:
        if body.instance_visible and not instance_visible_enabled:
            raise SharingDisabledError
        visibility_changed = body.instance_visible != project.instance_visible
        project.instance_visible = body.instance_visible

    db.commit()
    db.refresh(project)

    if visibility_changed:
        audit_event(
            "project.visibility_changed",
            actor=actor,
            project=project,
            instance_visible=str(project.instance_visible),
        )

    return project


_MAX_PROJECT_NAME_LENGTH = 255


def _clean_generated_project_name(name: str) -> str:
    """Collapse whitespace and truncate to the column's max length."""
    cleaned = " ".join(name.split())
    return cleaned[:_MAX_PROJECT_NAME_LENGTH].rstrip()


def apply_generated_project_name(
    db: Session, project_id: uuid.UUID, name: str
) -> str | None:
    """Write an auto-generated project name, guarded on ``name_is_default``
    inside the UPDATE itself so a user rename (or the registered-directory
    name it started with) landing at any point before the write wins.

    Returns ``None`` without writing when the project is gone, the flag is
    already clear, or the cleaned name is empty (the flag stays set in that
    last case, so a later attempt may still land). Never audited: project
    renames aren't audited today (see ``update_project``), and this keeps it
    that way.
    """
    project = db.get(Project, project_id)
    if project is None or not project.name_is_default:
        return None
    new_name = _clean_generated_project_name(name)
    if not new_name:
        return None
    # Setting updated_at to its own column value suppresses `onupdate`, and
    # the flag in the WHERE makes rename-wins hold atomically.
    result = cast(
        "CursorResult[Any]",
        db.execute(
            update(Project)
            .where(Project.id == project_id, Project.name_is_default.is_(True))
            .values(name=new_name, name_is_default=False, updated_at=Project.updated_at)
        ),
    )
    db.commit()
    if result.rowcount == 0:
        return None
    return new_name


def project_response(
    project: Project, access: Access, *, instance_visible_enabled: bool
) -> ProjectResponse:
    """A project's response, stamped with the access it was resolved under.

    The role is always resolved by the caller. The check below is defensive.
    Reports ``instance_visible=False`` while the setting is disabled, even
    when the row itself still carries the flag from before it was turned off.
    """
    role = access.role
    if role is None:  # pragma: no cover - defensive
        msg = "project_response called without a resolved role"
        raise AssertionError(msg)
    return ProjectResponse(
        id=project.id,
        name=project.name,
        description=project.description,
        path=project.path,
        workflow_url=project.workflow_url,
        workflow_sha=project.workflow_sha,
        instance_visible=instance_visible_enabled and project.instance_visible,
        is_personal=project.is_personal,
        name_is_default=project.name_is_default,
        effective_role=role,
        via_admin=access.via_admin,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )
