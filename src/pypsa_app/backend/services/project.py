"""Project listing, creation and the cascade that empties one on delete."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from pypsa_app.backend.errors import DomainError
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
from pypsa_app.backend.schemas.project import (
    ProjectListMeta,
    ProjectListResponse,
    ProjectResponse,
)
from pypsa_app.backend.services import run_control
from pypsa_app.backend.services.agent.session import delete_agent_session
from pypsa_app.backend.services.network_queries import delete_network_and_record
from pypsa_app.backend.services.project_workdir import delete_project_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)


class PersonalProjectError(DomainError):
    """A personal project was asked to rename or delete. Neither is allowed.

    It exists for every user unconditionally (``ensure_personal_project``) and
    cascades away with the account, so there is nothing for the caller to name
    or remove separately.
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


def project_contents(db: Session, project: Project) -> ProjectContents:
    """Everything attached to a project, in one place.

    The contents endpoint reports it and the cascade deletes it, so both read
    the same definition of what belongs to a project.
    """
    return ProjectContents(
        networks=list(
            db.scalars(select(Network).where(Network.project_id == project.id)).all()
        ),
        runs=list(db.scalars(select(Run).where(Run.project_id == project.id)).all()),
        reports=list(
            db.scalars(select(Report).where(Report.project_id == project.id)).all()
        ),
        sessions=list(
            db.scalars(
                select(AgentSession).where(AgentSession.project_id == project.id)
            ).all()
        ),
    )


def delete_project_cascade(
    project: Project, db: Session, registry: BackendRegistry
) -> None:
    """Delete a project and everything attached to it.

    Runs go last because deleting one talks to the backend, and a network's
    source_run_id is SET NULL anyway, so nothing here depends on the order.
    """
    if project.is_personal:
        raise PersonalProjectError

    contents = project_contents(db, project)

    for network in contents.networks:
        delete_network_and_record(network, db)
    for report in contents.reports:
        db.delete(report)
    db.commit()
    for session in contents.sessions:
        delete_agent_session(session, db)
    for run in contents.runs:
        run_control.delete_run(db, run, registry)

    # Before the row goes, since resolving the workdir reads the project.
    delete_project_dir(project)
    db.delete(project)
    db.commit()


def _build_project_field_map() -> FieldMap:
    """No facets left: the old ``owner`` filter is gone with per-row ownership,
    and a ``role`` facet is future work (phase 2), so only the text search
    (``text_fields`` in ``list_projects_page``) applies for now."""
    return {}


def list_projects_page(
    db: Session, user: User, filters: FilteredListParams
) -> ProjectListResponse:
    """List the projects visible to ``user``: memberships plus instance-visible ones.

    An admin's ordinary list is not exempted from that filter (unlike the old
    visibility one): the admin capability still resolves access to anything
    through ``require_project``, it just no longer widens what shows up here.
    """
    query = (
        select(Project)
        .options(selectinload(Project.members))
        .where(visible_projects_clause(user))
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
        data=[project_response(p, effective_role(user, p)) for p in projects],
        meta=ProjectListMeta.model_validate(list_meta(total, filters, len(projects))),
    )


def create_project(
    db: Session,
    *,
    owner: User,
    name: str,
    description: str | None,
    is_personal: bool = False,
) -> Project:
    """Create a project and its owner membership row in one commit.

    No ``path``: a registered (as opposed to provisioned) project needs its
    workflow_url/sha set atomically with the row, which this generic
    signature has no room for, so ``project_registry.register_project_dir``
    builds its own ``Project`` instead of calling this.
    """
    project = Project(
        user_id=owner.id,
        name=name,
        description=description,
        is_personal=is_personal,
    )
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def ensure_personal_project(db: Session, user: User) -> Project:
    """The user's personal project, creating it the first time. Idempotent.

    Called from every path that can bring a user into being (setup, register,
    create_user, OIDC JIT provisioning, ensure_system_user), so a user is never
    without one.
    """
    existing = db.scalar(
        select(Project)
        .options(selectinload(Project.members))
        .where(Project.user_id == user.id, Project.is_personal.is_(True))
    )
    if existing is not None:
        return existing
    return create_project(
        db, owner=user, name="Personal", description=None, is_personal=True
    )


def project_response(project: Project, access: Access) -> ProjectResponse:
    """A project's response, stamped with the access it was resolved under.

    ``access.role`` is only ``None`` before a caller has cleared a project
    dependency at all, which never happens here: every call site first
    resolved (or itself is) the access that let it reach this project.
    """
    role = access.role
    if role is None:  # pragma: no cover - defensive, see docstring above
        msg = "project_response called without a resolved role"
        raise AssertionError(msg)
    return ProjectResponse(
        id=project.id,
        name=project.name,
        description=project.description,
        path=project.path,
        workflow_url=project.workflow_url,
        workflow_sha=project.workflow_sha,
        workflow_ref=project.workflow_ref,
        instance_visible=project.instance_visible,
        is_personal=project.is_personal,
        effective_role=role,
        via_admin=access.via_admin,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )
