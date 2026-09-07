"""Project listing and the cascade that empties one on delete."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import or_, select

from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
)
from pypsa_app.backend.models import (
    AgentSession,
    Network,
    Permission,
    Project,
    Report,
    Run,
    User,
    Visibility,
)
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.permissions import has_permission
from pypsa_app.backend.schemas.project import (
    ProjectListMeta,
    ProjectListResponse,
    ProjectResponse,
)
from pypsa_app.backend.services.agent.session import delete_agent_session
from pypsa_app.backend.services.network_queries import delete_network_and_record
from pypsa_app.backend.services.project_workdir import delete_project_dir
from pypsa_app.backend.services.run_queries import delete_run_and_remote

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)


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
    contents = project_contents(db, project)

    for network in contents.networks:
        delete_network_and_record(network, db)
    for report in contents.reports:
        db.delete(report)
    db.commit()
    for session in contents.sessions:
        delete_agent_session(session, db)
    for run in contents.runs:
        delete_run_and_remote(run, db, registry)

    # Before the row goes, since resolving the workdir reads the project.
    delete_project_dir(project)
    db.delete(project)
    db.commit()


def _build_project_field_map(user: User, db: Session) -> FieldMap:
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "owner": FieldSpec(
            Project.user_id, lambda s: user.id if s == "me" else username_to_id(s)
        ),
        "visibility": FieldSpec(Project.visibility, enum_coercer(Visibility)),
    }


def list_projects_page(
    db: Session, user: User, filters: FilteredListParams
) -> ProjectListResponse:
    """List projects with pagination and filtering.

    Skips the visibility filter for PROJECTS_MANAGE_ALL holders.
    """
    query = select(Project)

    if not has_permission(user, Permission.PROJECTS_MANAGE_ALL):
        query = query.where(
            or_(
                Project.user_id == user.id,
                Project.visibility == Visibility.PUBLIC,
            )
        )

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _build_project_field_map(user, db),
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
        data=[ProjectResponse.model_validate(p) for p in projects],
        meta=ProjectListMeta.model_validate(list_meta(total, filters, len(projects))),
    )
