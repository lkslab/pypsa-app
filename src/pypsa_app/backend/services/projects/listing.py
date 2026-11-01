"""Project listing: the member page and the admin page."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

from pypsa_app.backend.listing import (
    FieldMap,
    apply_filter_to_query,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
    Run,
    User,
)
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.common import FilteredListParams, ListMeta
from pypsa_app.backend.schemas.project import (
    AdminProjectListResponse,
    AdminProjectResponse,
    ProjectListMeta,
    ProjectListResponse,
)
from pypsa_app.backend.services.access.policy import (
    effective_role,
    visible_projects_clause,
)
from pypsa_app.backend.services.projects.project import project_response
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy import ScalarSelect, Select
    from sqlalchemy.orm import InstrumentedAttribute, Session


def _build_project_field_map() -> FieldMap:
    """No facets yet, filtering is the text search only."""
    return {}


def list_projects_page(
    db: Session, user: User, filters: FilteredListParams
) -> ProjectListResponse:
    """List the projects visible to ``user``, memberships plus instance-visible ones."""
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
            )
            for p in projects
        ],
        meta=ProjectListMeta.model_validate(list_meta(total, filters, len(projects))),
    )


def _count_subquery(
    model: type[Run | Report | AgentSession | ProjectMember],
    project_id_col: InstrumentedAttribute[uuid.UUID],
) -> ScalarSelect[int]:
    """A correlated ``COUNT(*)`` of ``model`` rows belonging to the outer project."""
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
    """The owners of ``project_ids``, keyed by project id."""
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
    """List every project (admin only), owners and content counts included."""
    query: Select[tuple[Project, int, int, int, int]] = select(
        Project,
        _count_subquery(ProjectMember, ProjectMember.project_id).label("member_count"),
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
            instance_visible=project.instance_visible,
            owners=[
                UserPublicResponse.model_validate(u)
                for u in owners_by_project.get(project.id, [])
            ],
            member_count=members,
            run_count=runs,
            report_count=reports,
            session_count=sessions,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )
        for project, members, runs, reports, sessions in rows
    ]

    return AdminProjectListResponse(
        data=data, meta=ListMeta.model_validate(list_meta(total, filters, len(rows)))
    )
