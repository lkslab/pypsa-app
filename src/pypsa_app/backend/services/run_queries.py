"""Run listing/filtering, shared by the resource and admin routes.

Read-only reporting on the runs table; deletion lives in ``run_control.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement, Select
    from sqlalchemy.orm import Session

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
    project_coercer,
)
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.policy import Access, effective_role, visible_projects_clause
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.run import (
    RunJobFailure,
    RunListMeta,
    RunListResponse,
    RunNetworkSummary,
    RunResponse,
    RunSummary,
)


def _resolved_role(access: Access) -> ProjectRole:
    """``access.role``, or an assertion — every call site here first resolved
    (or itself is) the access that let it reach the run."""
    role = access.role
    if role is None:  # pragma: no cover - defensive, see docstring above
        msg = "run summary/response called without a resolved role"
        raise AssertionError(msg)
    return role


def _run_summary_fields(run: Run, role: ProjectRole) -> dict[str, Any]:
    """The fields ``RunSummary`` (and, extended, ``RunResponse``) serializes.

    Reads only columns and the ``owner``/``backend``/``project`` relationships
    the list and detail queries already eager-load — never ``run.networks`` or
    ``run.jobs`` (behind ``run.failed_job``), which a per-row access here would
    turn into an extra query per listed run.
    """
    return {
        "id": run.id,
        "status": run.status,
        "kind": run.kind,
        "owner": UserPublicResponse.model_validate(run.owner),
        "project_id": run.project_id,
        "effective_role": role,
        "agent_session_id": run.agent_session_id,
        "backend": BackendPublicResponse.model_validate(run.backend),
        "created_at": run.created_at,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "workflow": run.workflow,
        "configfile": run.configfile,
        "git_ref": run.git_ref,
        "git_sha": run.git_sha,
        "git_dirty": run.git_dirty,
        "total_job_count": run.total_job_count,
        "jobs_finished": run.jobs_finished,
        "exit_code": run.exit_code,
        "status_reason": run.status_reason,
        "has_config_snapshot": run.has_config_snapshot,
    }


def run_summary(run: Run, access: Access) -> RunSummary:
    """A run's list-row response. Never touches ``run.networks``/``run.jobs``,
    so listing a run with many job rows costs no more than one without."""
    return RunSummary(**_run_summary_fields(run, _resolved_role(access)))


def run_response(run: Run, access: Access) -> RunResponse:
    """A run's full detail response, stamped with the access it was resolved
    under. Unlike ``run_summary``, reads ``run.networks`` and ``run.failed_job``
    (over ``run.jobs``), each a query of its own for a detail/create route's
    single row — never called from the list path."""
    role = _resolved_role(access)
    failed_job = run.failed_job
    return RunResponse(
        **_run_summary_fields(run, role),
        snakemake_args=run.snakemake_args,
        extra_files=run.extra_files,
        callback_url=run.callback_url,
        networks=[RunNetworkSummary.model_validate(n) for n in run.networks],
        error=run.error,
        failed_job=(
            RunJobFailure.model_validate(failed_job) if failed_job is not None else None
        ),
    )


def _build_run_field_map(user: User, db: Session) -> FieldMap:
    # 'owner' accepts "me" (current user) or a username.
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "status": FieldSpec(Run.status, enum_coercer(RunStatus)),
        "workflow": FieldSpec(Run.workflow, str),
        "owner": FieldSpec(
            Run.user_id, lambda s: user.id if s == "me" else username_to_id(s)
        ),
        "git_ref": FieldSpec(Run.git_ref, str),
        "configfile": FieldSpec(Run.configfile, str),
        "backend": FieldSpec(
            Run.backend_id, name_to_id(db, SnakedispatchBackend, "name", "backend")
        ),
        "project": FieldSpec(Run.project_id, project_coercer),
    }


def _run_filter_options(
    db: Session, restrict_clause: ColumnElement[bool] | None
) -> dict[str, Any]:
    """The values each run filter dropdown should offer.

    Scoped by the same predicate as the rows, so a dropdown never names a
    workflow or an owner whose runs the caller cannot see.
    """

    def distinct(col: Any) -> list[Any]:
        stmt = select(col).where(col.isnot(None)).distinct()
        if restrict_clause is not None:
            stmt = stmt.join(Project, Run.project_id == Project.id).where(
                restrict_clause
            )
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


def _list_runs(
    db: Session, user: User, filters: FilteredListParams, *, restrict: bool
) -> RunListResponse:
    """The query and response shared by the ordinary and admin run lists.

    ``restrict`` scopes to ``visible_projects_clause`` for the ordinary list;
    the admin list passes ``False`` to see every row, still stamping each with
    the admin's own resolved role.
    """
    restrict_clause = visible_projects_clause(user) if restrict else None

    filter_options = _run_filter_options(db, restrict_clause)

    query: Select[tuple[Run]] = (
        select(Run)
        .options(
            joinedload(Run.owner),
            joinedload(Run.backend),
            joinedload(Run.project).selectinload(Project.members),
        )
        .join(Project, Run.project_id == Project.id)
    )
    if restrict_clause is not None:
        query = query.where(restrict_clause)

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
        data=[run_summary(r, effective_role(user, r.project)) for r in runs],
        meta=RunListMeta.model_validate(
            {**list_meta(total, filters, len(runs)), **filter_options}
        ),
    )


def list_runs_page(
    db: Session, user: User, filters: FilteredListParams
) -> RunListResponse:
    """List the runs visible to ``user``: memberships plus instance-visible
    projects, same universe as ``list_projects_page``. No admin bypass: an
    admin's ordinary list looks exactly like a member's."""
    return _list_runs(db, user, filters, restrict=True)


def list_all_runs_page(
    db: Session, admin: User, filters: FilteredListParams
) -> RunListResponse:
    """List every run, for the admin management route alone.

    Distinct from ``list_runs_page``: this is the one place a caller's reach is
    not bounded by ``visible_projects_clause``, gated instead by the
    ``PROJECTS_MANAGE_ALL`` permission at the route.
    """
    return _list_runs(db, admin, filters, restrict=False)


__all__ = ["list_all_runs_page", "list_runs_page", "run_response", "run_summary"]
