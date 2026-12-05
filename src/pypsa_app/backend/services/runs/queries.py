"""Run listing/filtering, shared by the resource and admin routes.

Read-only reporting on the runs table; deletion lives in ``control.py``.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy import ColumnElement, Select
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.common import FilteredListParams

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.listing import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    apply_pagination,
    enum_coercer,
    list_meta,
    name_to_id,
    project_coercer,
)
from pypsa_app.backend.models import (
    ComputeBackendRow,
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    ProjectRole,
    Run,
    RunJob,
    RunJobCache,
    RunJobStatus,
    RunStatus,
    User,
)
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.run import (
    RunJobFailure,
    RunListMeta,
    RunListResponse,
    RunResponse,
    RunSummary,
    RunWork,
)
from pypsa_app.backend.services import metering
from pypsa_app.backend.services.access.policy import (
    Access,
    effective_role,
    resolved_role,
    visible_projects_clause,
)
from pypsa_app.backend.services.metering import Cost, run_core_seconds, run_cost
from pypsa_app.backend.services.monitor_subjects import armed_subject_ids
from pypsa_app.backend.services.runs import record
from pypsa_app.backend.services.runs.callback import redacted_callback_url
from pypsa_app.backend.services.runs.status import REASON_BUDGET
from pypsa_app.backend.settings import settings


def load_run(db: Session, run_id: UUID) -> Run | None:
    """A run with its backend and its project with members, in one query.

    ``Project.members`` is loaded too, so ``effective_role`` runs no extra query.
    Job rows are not loaded: the routes that need them read them on demand
    (``record.job_rows``, ``record.earliest_failed_job``), so the other run
    routes cost the same whatever the job count.
    """
    return (
        db.scalars(
            select(Run)
            .options(
                joinedload(Run.backend),
                joinedload(Run.project).selectinload(Project.members),
            )
            .where(Run.id == run_id)
        )
        .unique()
        .first()
    )


def _run_summary_fields(run: Run, role: ProjectRole) -> dict[str, Any]:
    """The fields ``RunSummary`` (and, extended, ``RunResponse``) serializes.

    Reads only eager-loaded columns and relationships, never ``run.jobs``,
    which would add a query per listed run.
    """
    return {
        "id": run.id,
        "status": run.status,
        "study_id": run.study_id,
        "project_id": run.project_id,
        "effective_role": role,
        "agent_session_id": run.agent_session_id,
        "backend": BackendPublicResponse.model_validate(run.backend),
        "created_at": run.created_at,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "workflow": run.workflow,
        "configfile": run.configfile,
        "git_sha": run.git_sha,
        "git_dirty": run.git_dirty,
        "total_job_count": run.total_job_count,
        "jobs_finished": run.jobs_finished,
        "exit_code": run.exit_code,
        "status_reason": run.status_reason,
        "cancelled_for_budget": (
            run.status == RunStatus.CANCELLED and run.status_reason == REASON_BUDGET
        ),
        "telemetry_missing": run.telemetry_missing,
        "has_config_snapshot": run.has_config_snapshot,
        "cancelling": run.cancelling,
        "published": run.published,
    }


def run_summary(
    run: Run, access: Access, cost: Cost, *, monitored: bool = False
) -> RunSummary:
    """A run's list-row response. Never touches ``run.jobs``,
    so listing a run with many job rows costs no more than one without."""
    return RunSummary(
        **_run_summary_fields(run, resolved_role(access)),
        monitored=monitored,
        cost=CostBlock.model_validate(asdict(cost)),
    )


def _run_work(db: Session, run: Run) -> RunWork:
    """The run's work summary, counted in one aggregate query."""
    computed = (
        RunJob.status == RunJobStatus.COMPLETED
    ) & RunJob.cache.is_distinct_from(RunJobCache.HIT)
    total, hits, done = db.execute(
        select(
            func.count(),
            func.count().filter(RunJob.cache == RunJobCache.HIT),
            func.count().filter(computed),
        ).where(RunJob.run_id == run.id)
    ).one()
    return RunWork(
        up_to_date=(
            run.status == RunStatus.COMPLETED
            and not run.telemetry_missing
            and total == 0
        ),
        jobs_computed=done,
        cache_hits=hits,
    )


def run_response(
    db: Session, run: Run, access: Access, *, monitored: bool = False
) -> RunResponse:
    """A run's full detail response, stamped with the access it was resolved
    under. Unlike ``run_summary``, reads ``record.earliest_failed_job``,
    one single-row query, affordable for a single run but never called from
    the list path."""
    role = resolved_role(access)
    failed_job = record.earliest_failed_job(db, run.id)
    return RunResponse(
        **_run_summary_fields(run, role),
        monitored=monitored,
        cost=CostBlock.model_validate(asdict(run_cost(db, run.id))),
        core_seconds=run_core_seconds(db, run.id),
        snakemake_args=run.snakemake_args,
        pull=run.pull,
        keep=run.keep or [],
        callback_url=redacted_callback_url(run.callback_url),
        error=run.error,
        failed_job=(
            RunJobFailure.model_validate(failed_job) if failed_job is not None else None
        ),
        skipped_paths=run.skipped_paths,
        work=_run_work(db, run),
    )


def _build_run_field_map(db: Session) -> FieldMap:
    return {
        "status": FieldSpec(Run.status, enum_coercer(RunStatus)),
        "workflow": FieldSpec(Run.workflow, str),
        "configfile": FieldSpec(Run.configfile, str),
        "backend": FieldSpec(
            Run.backend_id, name_to_id(db, ComputeBackendRow, "name", "backend")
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

    return {
        # Declaration order, not alphabetical: it is the run lifecycle.
        "statuses": [s for s in RunStatus if s in present_statuses],
        "workflows": distinct(Run.workflow),
        "configfiles": distinct(Run.configfile),
        "backends": (
            db.scalars(
                select(ComputeBackendRow)
                .where(ComputeBackendRow.id.in_(backend_ids))
                .order_by(ComputeBackendRow.name)
            ).all()
            if backend_ids
            else None
        ),
    }


def _run_id_text(db: Session) -> Any:
    """``Run.id`` as the hyphenated text ``LedgerEntry.source_id`` stores.

    SQLite casts a UUID to bare hex, so the dashes are put back there.
    """
    if db.get_bind().dialect.name != "sqlite":
        return cast(Run.id, String)
    hexed = cast(Run.id, String)
    return (
        func.substr(hexed, 1, 8)
        + "-"
        + func.substr(hexed, 9, 4)
        + "-"
        + func.substr(hexed, 13, 4)
        + "-"
        + func.substr(hexed, 17, 4)
        + "-"
        + func.substr(hexed, 21)
    )


def _cost_sort_expression(db: Session) -> Any:
    """Run spend in micro-units, a correlated subquery so it sorts like a column."""
    return (
        select(-func.coalesce(func.sum(LedgerEntry.amount), 0))
        .where(
            LedgerEntry.kind == LedgerKind.USAGE,
            LedgerEntry.meter.in_((Meter.COMPUTE, Meter.EXEC)),
            LedgerEntry.source_kind == "run",
            LedgerEntry.source_id == _run_id_text(db),
        )
        .correlate(Run)
        .scalar_subquery()
    )


def _list_runs(
    db: Session, user: User, filters: FilteredListParams, *, restrict: bool
) -> RunListResponse:
    """The query and response shared by the ordinary and admin run lists.

    ``restrict=True`` scopes to ``visible_projects_clause``. The admin route
    passes ``False`` to see every row, each still stamped with the caller's
    own resolved role.
    """
    visible_enabled = settings.sharing_instance_visible_enabled
    restrict_clause = (
        visible_projects_clause(user, instance_visible_enabled=visible_enabled)
        if restrict
        else None
    )

    filter_options = _run_filter_options(db, restrict_clause)

    query: Select[tuple[Run]] = (
        select(Run)
        .options(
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
        _build_run_field_map(db),
        text_fields=(Run.workflow, Run.configfile),
    )

    runs_query, total = apply_pagination(
        query,
        Run,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "status", "workflow", "cost"},
        sort_expressions={"cost": _cost_sort_expression(db)},
    )
    runs = db.scalars(runs_query).all()
    armed = armed_subject_ids(db, user=user, subject_ids=[r.id for r in runs])
    costs = metering.run_costs(db, [r.id for r in runs])

    return RunListResponse(
        data=[
            run_summary(
                r,
                effective_role(
                    user, r.project, instance_visible_enabled=visible_enabled
                ),
                costs[r.id],
                monitored=r.id in armed,
            )
            for r in runs
        ],
        meta=RunListMeta.model_validate(
            {**list_meta(total, filters, len(runs)), **filter_options}
        ),
    )


def list_runs_page(
    db: Session, user: User, filters: FilteredListParams
) -> RunListResponse:
    """List the runs visible to ``user``, memberships plus instance-visible
    projects, the same universe as ``list_projects_page``. An admin's ordinary
    list looks exactly like a member's, with no bypass."""
    return _list_runs(db, user, filters, restrict=True)


def list_all_runs_page(
    db: Session, admin: User, filters: FilteredListParams
) -> RunListResponse:
    """List every run, for the admin management route alone.

    Distinct from ``list_runs_page``, this is the one place a caller's reach
    isn't bounded by ``visible_projects_clause``, gated instead by
    ``require_admin`` at the route.
    """
    return _list_runs(db, admin, filters, restrict=False)


__all__ = [
    "list_all_runs_page",
    "list_runs_page",
    "load_run",
    "run_response",
    "run_summary",
]
