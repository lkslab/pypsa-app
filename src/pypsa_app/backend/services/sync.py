"""Background sync of non-terminal runs from Snakedispatch backends."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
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
)
from pypsa_app.backend.models import (
    Permission,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    Visibility,
)
from pypsa_app.backend.permissions import has_permission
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
from pypsa_app.backend.services.snakedispatch import SnakedispatchError

logger = logging.getLogger(__name__)

# Hold references to fire-and-forget callback tasks to prevent garbage collection.
_background_tasks: set[asyncio.Task] = set()

# Statuses where the dispatch backend job has settled, so we stop polling it.
# UPLOADING belongs here because the backend job is done even though the local
# output import is still running.
SETTLED_STATUSES = {
    RunStatus.UPLOADING,
    RunStatus.COMPLETED,
    RunStatus.FAILED,
    RunStatus.ERROR,
    RunStatus.CANCELLED,
}

# Statuses where import has already been triggered or finished
_IMPORT_TRIGGERED_STATUSES = {RunStatus.UPLOADING, RunStatus.COMPLETED, RunStatus.ERROR}

_SYNC_FIELDS = [
    "workflow",
    "configfile",
    "git_ref",
    "git_sha",
    "exit_code",
    "started_at",
    "completed_at",
    "total_job_count",
    "jobs_finished",
]


# The truly terminal statuses (UPLOADING is settled at the backend but not final).
TERMINAL_STATUSES = SETTLED_STATUSES - {RunStatus.UPLOADING}

_CALLBACK_STATUSES = TERMINAL_STATUSES

_DATETIME_FIELDS = {"started_at", "completed_at"}


def _coerce(field: str, value: object) -> object:
    """Snakedispatch sends timestamps as ISO strings; the columns are TIMESTAMP.

    SQLite's DateTime type rejects strings outright (postgres coerces them), so
    parse here rather than relying on the dialect.
    """
    if field in _DATETIME_FIELDS and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            logger.warning("Unparsable %s from Snakedispatch: %r", field, value)
            return None
    return value


def delete_run_and_remote(run: Run, db: Session) -> str:
    """Delete a run from the DB, cleaning up remotely first. Returns a message.

    Remote cleanup failures are logged, not raised, so the row always goes away.
    """
    client = backend_registry.get_client(run.backend_id)
    if client:
        try:
            client.delete_job(str(run.job_id))
        except Exception:
            logger.warning(
                "Remote cleanup failed for run %s", run.job_id, exc_info=True
            )

    db.delete(run)
    db.commit()
    return "Run removed"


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
    }


def _run_filter_options(db: Session, user_filter: Any | None) -> dict[str, Any]:
    """The values each run filter dropdown should offer.

    Scoped by the same visibility predicate as the rows, so a dropdown never
    names a workflow or an owner whose runs the caller cannot see.
    """

    def distinct(col: Any) -> list[Any]:
        stmt = select(col).where(col.isnot(None)).distinct()
        if user_filter is not None:
            stmt = stmt.where(user_filter)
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
            Run.visibility == Visibility.PUBLIC,
        )
        if not is_admin
        else None
    )

    filter_options = _run_filter_options(db, user_filter)

    query = select(Run).options(joinedload(Run.owner), joinedload(Run.backend))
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


def _apply_status_transition(
    run: Run, raw_status: Any, db: Session
) -> tuple[bool, bool]:
    """Reconcile run.status from the backend's reported status.

    Returns ``(changed, enqueue_import)``: ``changed`` marks a status update for
    the caller's flush; ``enqueue_import`` signals the completed-with-pending-
    import case, where the output import task must be dispatched and no callback
    fires yet.
    """
    if not raw_status:
        return False, False
    try:
        new_status = RunStatus(raw_status)
    except ValueError:
        logger.warning(
            "Unknown status %r from Snakedispatch for run %s, ignoring",
            raw_status,
            run.job_id,
        )
        return False, False

    completed_with_import_pending = (
        new_status == RunStatus.COMPLETED
        and run.status not in _IMPORT_TRIGGERED_STATUSES
    )
    if completed_with_import_pending and run.import_networks:
        run.status = RunStatus.UPLOADING
        db.flush()
        return False, True
    if completed_with_import_pending:
        run.status = RunStatus.COMPLETED
        return True, False
    if run.status != new_status:
        run.status = new_status
        return True, False
    return False, False


def _enqueue_output_import(run: Run) -> None:
    """Dispatch the background task that imports a completed run's outputs."""
    # Lazy import breaks the services<->tasks import cycle.
    from pypsa_app.backend.tasks import import_run_outputs_task  # noqa: PLC0415

    import_run_outputs_task.apply_async(kwargs={"job_id": str(run.job_id)})


def sync_run_from_job(run: Run, job: dict, db: Session) -> bool:
    """Update a Run record from a Snakedispatch response dict.

    Returns:
        True if a callback should be fired after the transaction commits.
    """
    old_status = run.status
    changed = False
    for field in _SYNC_FIELDS:
        new_val = _coerce(field, job.get(field))
        if new_val is not None and getattr(run, field) != new_val:
            setattr(run, field, new_val)
            changed = True

    status_changed, enqueue_import = _apply_status_transition(
        run, job.get("status"), db
    )
    if enqueue_import:
        _enqueue_output_import(run)
        return False
    changed = changed or status_changed

    if changed:
        db.flush()

    return run.status in _CALLBACK_STATUSES and old_status not in _CALLBACK_STATUSES


def sync_non_terminal_runs() -> list[PendingCallback]:
    """Poll all backends and update runs that haven't reached a terminal state.

    Returns the callbacks to fire, for the async caller to send once this
    function's DB session is closed.
    """
    callbacks: list[PendingCallback] = []
    db = new_session()
    try:
        non_terminal = db.scalars(
            select(Run).where(Run.status.notin_(SETTLED_STATUSES))
        ).all()
        if not non_terminal:
            return callbacks

        for backend_id, client in backend_registry.all_clients().items():
            backend_runs = [r for r in non_terminal if r.backend_id == backend_id]
            if not backend_runs:
                continue
            callback_runs: list[Run] = []
            for run in backend_runs:
                try:
                    job = client.get_job(str(run.job_id))
                    if sync_run_from_job(run, job, db):
                        callback_runs.append(run)
                except SnakedispatchError as exc:
                    if exc.status_code == 404:  # noqa: PLR2004
                        logger.warning(
                            "Run %s not found on backend %s, marking as ERROR",
                            run.job_id,
                            backend_id,
                        )
                        run.status = RunStatus.ERROR
                        callback_runs.append(run)
                    else:
                        logger.warning(
                            "Transient error syncing run %s on backend %s: %s",
                            run.job_id,
                            backend_id,
                            exc.detail,
                        )
                except Exception:
                    logger.warning(
                        "Unexpected error syncing run %s on backend %s",
                        run.job_id,
                        backend_id,
                        exc_info=True,
                    )
            try:
                db.commit()
            except Exception:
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


async def run_sync_loop(interval: float = 10.0) -> None:
    """Periodically sync non-terminal runs in a background thread."""
    while True:
        await asyncio.sleep(interval)
        try:
            callbacks = await asyncio.to_thread(sync_non_terminal_runs)
            for cb in callbacks:
                task = asyncio.create_task(send_async(cb))
                _background_tasks.add(task)
                task.add_done_callback(_background_tasks.discard)
        except Exception:
            logger.warning("Background run sync failed", exc_info=True)
