"""Run listing/filtering, shared by the resource and admin routes, and deletion.

``list_runs_page`` and its filter/facet plumbing are read-only reporting on
the runs table. ``delete_run_and_remote`` lands here too since deleting a run
reads as a write on the same table the list endpoints serve.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.backend_registry import BackendRegistry

from sqlalchemy import or_, select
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
    Permission,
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
from pypsa_app.backend.services.backend_registry import is_local_backend
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_live import cancel_prefect_run
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES

logger = logging.getLogger(__name__)


def _cancel_prefect_run_blocking(run_id: Any) -> None:
    """Bridge into async ``cancel_prefect_run`` from sync code, loop or no loop.

    Every known caller (the delete routes) runs on FastAPI's sync threadpool —
    a plain OS thread with no event loop of its own — so ``asyncio.run`` is the
    common path taken below. A caller that somehow already had a loop running
    in this thread would make ``asyncio.run`` raise "cannot be called from a
    running event loop"; the fallback bridges through a short-lived thread
    instead, so this stays safe without forcing the whole call chain up to the
    route to become async.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(cancel_prefect_run(run_id))
        return
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, cancel_prefect_run(run_id)).result()


def delete_run_and_remote(run: Run, db: Session, registry: BackendRegistry) -> str:
    """Delete a run from the DB, cleaning up remotely first. Returns a message.

    Every run, local or HPC, executes as a Prefect flow (``Run.id`` is the
    flow run's own id): a still-non-terminal row always gets a best-effort
    ``cancel_prefect_run`` first, since deleting the row without cancelling it
    would orphan that execution regardless of backend. An HPC run additionally
    has a launcher job once its wrapper flow submitted one (``git_sha`` set,
    the launcher's own signal that a job exists), cleaned up here
    independently of whether the cancel above succeeded. Remote cleanup
    failures are logged, not raised, so the row always goes away. Never
    touches the workdir either way — the row is bookkeeping, the files are not.
    """
    if run.status not in TERMINAL_STATUSES:
        try:
            _cancel_prefect_run_blocking(run.id)
        except Exception:
            logger.warning("Prefect cancel failed for run %s", run.id, exc_info=True)

    if (
        not is_local_backend(run.backend)
        and run.git_sha is not None
        and run.project is not None
    ):
        backend = registry.get_backend(run.backend_id)
        if backend:
            try:
                backend.delete(str(run.id), str(project_dir(run.project)))
            except Exception:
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


__all__ = ["delete_run_and_remote", "list_runs_page"]
