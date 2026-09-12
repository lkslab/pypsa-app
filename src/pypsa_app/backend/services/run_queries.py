"""Run listing/filtering, shared by the resource and admin routes.

Read-only reporting on the runs table; deletion lives in ``run_control.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from sqlalchemy import ColumnElement, Select, and_, case, or_, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
    nullable_project_coercer,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    Visibility,
)
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.permissions import is_admin
from pypsa_app.backend.schemas.run import (
    RunListMeta,
    RunListResponse,
    RunSummary,
)

# Bridge (Task 4 cuts runs over to project roles): Run still carries its own
# ``visibility`` and is authorized like the old Network was, so the query-side
# helpers permissions.py dropped for networks are kept here, narrowed to Run.


def _join_project[T: Select[Any]](query: T) -> T:
    return query.outerjoin(Project, Run.project_id == Project.id)


def _effective_visibility_clause() -> ColumnElement[bool]:
    return or_(
        and_(Run.project_id.is_(None), Run.visibility == Visibility.PUBLIC),
        Project.instance_visible.is_(True),
    )


def _effective_visibility_column() -> ColumnElement[Visibility]:
    return case(
        (Run.project_id.is_(None), Run.visibility),
        (Project.instance_visible.is_(True), Visibility.PUBLIC.value),
        else_=Visibility.PRIVATE.value,
    )


def _build_run_field_map(user: User, db: Session) -> FieldMap:
    # 'owner' accepts "me" (current user) or a username.
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "status": FieldSpec(Run.status, enum_coercer(RunStatus)),
        # The effective one, so the facet selects the rows whose badge says so.
        "visibility": FieldSpec(
            _effective_visibility_column(), enum_coercer(Visibility)
        ),
        "workflow": FieldSpec(Run.workflow, str),
        "owner": FieldSpec(
            Run.user_id, lambda s: user.id if s == "me" else username_to_id(s)
        ),
        "git_ref": FieldSpec(Run.git_ref, str),
        "configfile": FieldSpec(Run.configfile, str),
        "backend": FieldSpec(
            Run.backend_id, name_to_id(db, SnakedispatchBackend, "name", "backend")
        ),
        "project": FieldSpec(Run.project_id, nullable_project_coercer),
    }


def _run_filter_options(db: Session, user_filter: Any | None) -> dict[str, Any]:
    """The values each run filter dropdown should offer.

    Scoped by the same visibility predicate as the rows, so a dropdown never
    names a workflow or an owner whose runs the caller cannot see.
    """

    def distinct(col: Any) -> list[Any]:
        stmt = select(col).where(col.isnot(None)).distinct()
        if user_filter is not None:
            stmt = _join_project(stmt).where(user_filter)
        return sorted(db.scalars(stmt).all())

    present_statuses = set(distinct(Run.status))
    backend_ids = distinct(Run.backend_id)
    owner_ids = distinct(Run.user_id)

    return {
        # Declaration order, not alphabetical: it is the run lifecycle.
        "statuses": [s for s in RunStatus if s in present_statuses],
        "workflows": distinct(Run.workflow),
        "git_refs": distinct(Run.git_ref),
        "configfiles": distinct(Run.configfile),
        "backends": (
            db.scalars(
                select(SnakedispatchBackend)
                .where(SnakedispatchBackend.id.in_(backend_ids))
                .order_by(SnakedispatchBackend.name)
            ).all()
            if backend_ids
            else None
        ),
        "owners": (
            db.scalars(select(User).where(User.id.in_(owner_ids))).all()
            if owner_ids
            else None
        ),
    }


def list_runs_page(
    db: Session, user: User, filters: FilteredListParams
) -> RunListResponse:
    """List runs visible to the user, shared by the resource and admin routes.

    Skips the visibility filter for admins.
    """
    admin = is_admin(user)
    user_filter = (
        or_(
            Run.user_id == user.id,
            _effective_visibility_clause(),
        )
        if not admin
        else None
    )

    filter_options = _run_filter_options(db, user_filter)

    # The project is joined for everyone, not just for the visibility filter.
    # The facet reads it, and the loader keeps serialization off a per row query.
    query = _join_project(
        select(Run).options(
            joinedload(Run.owner), joinedload(Run.backend), joinedload(Run.project)
        )
    )
    if user_filter is not None:
        query = query.where(user_filter)

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _build_run_field_map(user, db),
        text_fields=(Run.workflow, Run.configfile),
    )

    runs_query, total = apply_pagination(
        query,
        Run,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "status", "workflow"},
    )
    runs = db.scalars(runs_query).all()

    return RunListResponse(
        data=[RunSummary.model_validate(r) for r in runs],
        meta=RunListMeta.model_validate(
            {**list_meta(total, filters, len(runs)), **filter_options}
        ),
    )


__all__ = ["list_runs_page"]
