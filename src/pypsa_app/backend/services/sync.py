"""Background sync of non-terminal runs from Snakedispatch backends."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.api.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
    project_coercer,
)
from pypsa_app.backend.models import (
    Permission,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    Visibility,
)
from pypsa_app.backend.permissions import (
    effective_visibility_clause,
    effective_visibility_column,
    has_permission,
    join_project,
)
from pypsa_app.backend.schemas.run import (
    RunListMeta,
    RunListResponse,
    RunSummary,
)
from pypsa_app.backend.services.backend_registry import backend_registry
from pypsa_app.backend.services.callback import (
    PendingCallback,
    pending_callback,
    send_async,
)
from pypsa_app.backend.services.run_live import cancel_prefect_run
from pypsa_app.backend.services.run_status import (
    TERMINAL_STATUSES,
    apply_job_snapshot,
)
from pypsa_app.backend.services.snakedispatch import SnakedispatchError

logger = logging.getLogger(__name__)


# Hold references to fire-and-forget callback tasks to prevent garbage collection.
_background_tasks: set[asyncio.Task[Any]] = set()

def delete_run_and_remote(run: Run, db: Session) -> str:
    """Delete a run from the DB, cleaning up remotely first. Returns a message.

    Remote cleanup failures are logged, not raised, so the row always goes away.

    A local run has no remote job to delete, but a non-terminal one is still
    executing as a Prefect flow: deleting the row without cancelling it would
    orphan that execution, so this best-effort cancels it first. Never touches
    the workdir either way — the row is bookkeeping, the files are not.
    """
    if run.snakedispatch_job_id is None:
        if run.status not in TERMINAL_STATUSES:
            try:
                asyncio.run(cancel_prefect_run(run.id))
            except Exception:  # noqa: BLE001 remote cleanup is best-effort, row still goes
                logger.warning(
                    "Local run cancel failed for run %s", run.id, exc_info=True
                )
    else:
        client = backend_registry.get_client(run.backend_id)
        if client:
            try:
                client.delete_job(str(run.snakedispatch_job_id))
            except Exception:  # noqa: BLE001 remote cleanup is best-effort, row still goes
                logger.warning(
                    "Remote cleanup failed for run %s", run.id, exc_info=True
                )

    db.delete(run)
    db.commit()
    return "Run removed"


def _build_run_field_map(user: User, db: Session) -> FieldMap:
    # 'owner' accepts "me" (current user) or a username.
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "status": FieldSpec(Run.status, enum_coercer(RunStatus)),
        # The effective one, so the facet selects the rows whose badge says so.
        "visibility": FieldSpec(
            effective_visibility_column(Run), enum_coercer(Visibility)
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
        "project": FieldSpec(Run.project_id, project_coercer),
    }


def _run_filter_options(db: Session, user_filter: Any | None) -> dict[str, Any]:
    """The values each run filter dropdown should offer.

    Scoped by the same visibility predicate as the rows, so a dropdown never
    names a workflow or an owner whose runs the caller cannot see.
    """

    def distinct(col: Any) -> list[Any]:
        stmt = select(col).where(col.isnot(None)).distinct()
        if user_filter is not None:
            stmt = join_project(stmt, Run).where(user_filter)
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

    Skips the visibility filter for RUNS_MANAGE_ALL holders.
    """
    is_admin = has_permission(user, Permission.RUNS_MANAGE_ALL)
    user_filter = (
        or_(
            Run.user_id == user.id,
            effective_visibility_clause(Run),
        )
        if not is_admin
        else None
    )

    filter_options = _run_filter_options(db, user_filter)

    # The project is joined for everyone, not just for the visibility filter.
    # The facet reads it, and the loader keeps serialization off a per row query.
    query = join_project(
        select(Run).options(
            joinedload(Run.owner), joinedload(Run.backend), joinedload(Run.project)
        ),
        Run,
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


def sync_run_from_job(run: Run, job: dict[str, Any], db: Session) -> bool:
    """Update a Run record from a Snakedispatch response dict.

    Thin wrapper around ``run_status.apply_job_snapshot``: this caller polls
    a whole backend's runs in one transaction and commits once at the end
    (``_poll_backend_runs``), so it flushes here to keep the batch's later
    reads consistent ahead of that commit.

    Returns True when the run freshly entered a terminal status, so the caller
    fires its callback once after committing.
    """
    fresh_terminal = apply_job_snapshot(run, job)
    db.flush()
    return fresh_terminal


def _poll_backend_runs(
    backend_id: Any, client: Any, backend_runs: list[Run], db: Session
) -> list[Run]:
    """Sync one backend's runs, collecting the ones due a callback.

    Returns the runs for the caller to act on after it commits the batch. One
    run's failure is logged and never stops the rest.
    """
    callback_runs: list[Run] = []
    for run in backend_runs:
        try:
            job = client.get_job(str(run.snakedispatch_job_id))
            if sync_run_from_job(run, job, db):
                callback_runs.append(run)
        except SnakedispatchError as exc:
            if exc.status_code == 404:  # noqa: PLR2004
                logger.warning(
                    "Run %s not found on backend %s, marking as CRASHED",
                    run.id,
                    backend_id,
                )
                run.status = RunStatus.CRASHED
                callback_runs.append(run)
            else:
                logger.warning(
                    "Transient error syncing run %s on backend %s: %s",
                    run.id,
                    backend_id,
                    exc.detail,
                )
        except Exception:  # noqa: BLE001 one run's failure must not stop the batch
            logger.warning(
                "Unexpected error syncing run %s on backend %s",
                run.id,
                backend_id,
                exc_info=True,
            )
    return callback_runs


def sync_non_terminal_runs() -> list[PendingCallback]:
    """Poll all backends and update runs that haven't reached a terminal state.

    Returns the callbacks to fire, for the async caller to send once this
    function's DB session is closed.
    """
    callbacks: list[PendingCallback] = []
    db = new_session()
    try:
        # A row with no Snakedispatch job id yet is either a local run (never
        # polled here at all — its flow pushes status itself) or a
        # flow-wrapped HPC run whose flow hasn't submitted yet. Either way,
        # calling get_job("None") would 404 it into CRASHED, so it stays out
        # of this poll; the owning flow keeps polling it itself until 3.3
        # replaces this loop.
        non_terminal = db.scalars(
            select(Run).where(
                Run.status.notin_(TERMINAL_STATUSES),
                Run.snakedispatch_job_id.isnot(None),
            )
        ).all()
        if not non_terminal:
            return callbacks

        for backend_id, client in backend_registry.all_clients().items():
            backend_runs = [r for r in non_terminal if r.backend_id == backend_id]
            if not backend_runs:
                continue
            callback_runs = _poll_backend_runs(backend_id, client, backend_runs, db)
            try:
                db.commit()
            except Exception:  # noqa: BLE001 commit failure logged, other backends continue
                db.rollback()
                logger.warning(
                    "Sync commit failed for backend %s", backend_id, exc_info=True
                )
                continue
            callbacks.extend(
                cb for run in callback_runs if (cb := pending_callback(run))
            )
    finally:
        db.close()
    return callbacks


def _track(task: asyncio.Task[Any]) -> None:
    """Hold a fire-and-forget task so it is not garbage collected."""
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def run_sync_loop(interval: float = 10.0) -> None:
    """Periodically sync non-terminal runs and resume settled agent runs."""
    while True:
        await asyncio.sleep(interval)
        try:
            # Lazy import breaks the sync<->agent_resume cycle. Inside the try so
            # an import failure cannot kill all run syncing. Cached after success.
            from pypsa_app.backend.services.agent_resume import (  # noqa: PLC0415
                find_pending_resumes,
                start_resume_turn,
            )

            callbacks = await asyncio.to_thread(sync_non_terminal_runs)
            for cb in callbacks:
                _track(asyncio.create_task(send_async(cb)))
            resume_ids = await asyncio.to_thread(find_pending_resumes)
            for run_id in resume_ids:
                _track(asyncio.create_task(start_resume_turn(run_id)))
        except Exception:  # noqa: BLE001 loop must survive any one iteration's failure
            logger.warning("Background run sync failed", exc_info=True)
