"""Celery tasks for long-running PyPSA operations"""

import logging
import uuid as _uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast

import httpx
from sqlalchemy.orm import Session

from pypsa_app.backend.cache import cache
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, SnakedispatchBackend
from pypsa_app.backend.schemas.task import TaskResult, TaskResultResponse
from pypsa_app.backend.services.backend_registry import client_for_backend
from pypsa_app.backend.services.callback import send_now
from pypsa_app.backend.services.explore import get_explore as get_explore_service
from pypsa_app.backend.services.network import (
    import_network_file,
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.services.snakedispatch import SnakedispatchClient
from pypsa_app.backend.services.statistics import BatchSpec
from pypsa_app.backend.services.statistics import get_plot as get_plot_service
from pypsa_app.backend.services.statistics import (
    get_statistics as get_statistics_service,
)
from pypsa_app.backend.services.statistics import (
    get_statistics_batch as get_statistics_batch_service,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.queue import task_app
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.validation import validate_external_url

logger = logging.getLogger(__name__)


def _execute_task(self: Any, name: str, func: Callable, **kwargs: Any) -> TaskResult:
    """Execute task with progress tracking, error handling, and result formatting"""
    self.update_state(state="PROGRESS", meta={"status": f"{name} in progress"})
    try:
        data = func(**kwargs)
        # model_dump loses the TypedDict shape; the model's fields are TaskResult's.
        return cast(
            "TaskResult",
            TaskResultResponse(
                status="success",
                task_id=self.request.id,
                # SQLite stores naive datetimes; strip tzinfo but always generate UTC
                generated_at=datetime.now(UTC).replace(tzinfo=None).isoformat(),
                data=data,
                request=kwargs,
            ).model_dump(),
        )
    except Exception as e:
        logger.exception(
            "%s failed",
            name,
            extra={
                "task_id": self.request.id,
                "error": str(e),
                "error_type": type(e).__name__,
                **kwargs,
            },
        )
        return cast(
            "TaskResult",
            TaskResultResponse(
                status="error", task_id=self.request.id, error=sanitize_task_error(e)
            ).model_dump(),
        )


@task_app.task(bind=True, name="tasks.get_statistics")
def get_statistics_task(
    self: Any, *, file_paths: list[str], statistic: str, parameters: dict[str, Any]
) -> TaskResult:
    """Background task for statistics generation"""
    func = cache("statistics", ttl=settings.plot_cache_ttl)(get_statistics_service)
    return _execute_task(
        self,
        "Statistics generation",
        func,
        file_paths=file_paths,
        statistic=statistic,
        parameters=parameters,
    )


@task_app.task(bind=True, name="tasks.get_statistics_batch")
def get_statistics_batch_task(
    self: Any, *, file_paths: list[str], specs: list[BatchSpec]
) -> TaskResult:
    """Background task for several statistics over one network load.

    Uncached as a whole: the service caches each spec individually, so a batch
    that differs by one block still reuses the rest.
    """
    return _execute_task(
        self,
        "Statistics batch",
        get_statistics_batch_service,
        file_paths=file_paths,
        specs=specs,
    )


@task_app.task(bind=True, name="tasks.get_plot")
def get_plot_task(
    self: Any,
    *,
    file_paths: list[str],
    statistic: str,
    plot_type: str,
    parameters: dict[str, Any],
) -> TaskResult:
    """Background task for plot generation"""
    func = cache("plot", ttl=settings.plot_cache_ttl)(get_plot_service)
    return _execute_task(
        self,
        "Plot generation",
        func,
        file_paths=file_paths,
        statistic=statistic,
        plot_type=plot_type,
        parameters=parameters,
    )


@task_app.task(bind=True, name="tasks.get_explore")
def get_explore_task(
    self: Any, *, file_path: str, parameters: dict[str, Any]
) -> TaskResult:
    """Background task for explore map generation"""
    func = cache("explore", ttl=settings.plot_cache_ttl)(get_explore_service)
    return _execute_task(
        self,
        "Explore map generation",
        func,
        file_path=file_path,
        parameters=parameters,
    )


def _import_from_file(
    *, tmp_path: str, original_filename: str, user_id: str
) -> dict[str, Any]:
    """Import a temp network file into storage and create the DB record."""
    tmp = Path(tmp_path)
    user_uuid = _uuid.UUID(user_id)
    db = new_session()
    try:
        network = import_network_file(tmp, original_filename, user_uuid, db)
        db.commit()
        db.refresh(network)
        return {
            "network_id": str(network.id),
            "filename": network.filename,
            "size": network.file_size,
        }
    except Exception:
        db.rollback()
        raise
    finally:
        tmp.unlink(missing_ok=True)
        db.close()


def _import_from_url(*, url: str, user_id: str) -> dict[str, Any]:
    url_path = PurePosixPath(httpx.URL(url).path)
    if url_path.suffix.lower() != ".nc":
        msg = "URL must point to a .nc file"
        raise ValueError(msg)

    validate_external_url(url)

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    tmp = make_temp_path(user_id)
    try:
        timeout = httpx.Timeout(connect=10, read=30, write=None, pool=5)
        with httpx.stream("GET", url, follow_redirects=False, timeout=timeout) as resp:
            if resp.is_redirect:
                msg = "URL returned a redirect. Provide a direct download link."
                raise ValueError(msg)  # noqa: TRY301
            resp.raise_for_status()
            content_length = resp.headers.get("content-length")
            if content_length and int(content_length) > max_bytes:
                limit = settings.max_upload_size_mb
                msg = f"Remote file too large. Maximum: {limit} MB"
                raise ValueError(msg)  # noqa: TRY301
            stream_to_file_with_limit(resp.iter_bytes(), tmp, max_bytes)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return _import_from_file(
        tmp_path=str(tmp),
        original_filename=url_path.name or "network.nc",
        user_id=user_id,
    )


@task_app.task(bind=True, name="tasks.import_network_from_file")
def import_network_from_file_task(
    self: Any, *, tmp_path: str, original_filename: str, user_id: str
) -> TaskResult:
    """Import a previously-uploaded network file and create the DB record."""
    return _execute_task(
        self,
        "Network import",
        _import_from_file,
        tmp_path=tmp_path,
        original_filename=original_filename,
        user_id=user_id,
    )


@task_app.task(bind=True, name="tasks.import_network_from_url")
def import_network_from_url_task(self: Any, *, url: str, user_id: str) -> TaskResult:
    """Download a network from ``url`` and import it."""
    return _execute_task(
        self,
        "Network import from URL",
        _import_from_url,
        url=url,
        user_id=user_id,
    )


class _RunImportFailed(Exception):
    """Raised inside import_run_outputs_task to reach its one failure handler."""


def _finish_run(db: Session, run_pk: _uuid.UUID, status: RunStatus) -> None:
    """Record a run's final status and fire its callback.

    Re-fetches, because the caller may have rolled back the session and left
    its Run detached.
    """
    run = db.get(Run, run_pk)
    if run is None:
        return
    run.status = status
    db.commit()
    send_now(run)


def _mark_run_failed(db: Session, run_pk: _uuid.UUID, job_id: str) -> None:
    """Best-effort ERROR status. The task already failed; this must not add to it."""
    try:
        _finish_run(db, run_pk, RunStatus.ERROR)
    except Exception:
        logger.exception("Failed to mark run %s as ERROR", job_id)


def _import_one_output(
    db: Session,
    sd_client: SnakedispatchClient,
    run: Run,
    job_id: str,
    output_path: str,
) -> None:
    """Download one .nc output and import it as a network."""
    tmp = make_temp_path(run.user_id)
    try:
        sd_client.download_job_output_to_file(job_id, output_path, tmp)
        network = import_network_file(
            tmp,
            PurePosixPath(output_path).name,
            run.user_id,
            db,
            source_run_id=run.job_id,
            visibility=run.visibility,
            source_path=output_path,
        )
        logger.info(
            "Imported network %s from run %s output %s",
            network.id,
            job_id,
            output_path,
        )
    finally:
        tmp.unlink(missing_ok=True)


@task_app.task(bind=True, name="tasks.import_run_outputs")
def import_run_outputs_task(self: Any, *, job_id: str) -> None:
    """Download .nc outputs from a completed run and import them as networks.

    All or nothing: one failed import rolls the others back and the run ends
    ERROR, since a half-imported run is worse than none.

    Deliberately not routed through _execute_task like its siblings. Those
    answer a user who is polling, so their failure is a result envelope; this
    one is started by the sync loop and its failure is a run marked ERROR with
    a callback fired. There is nobody to hand an envelope to.
    """
    db = new_session()
    # Celery carries the id as a string, but job_id is a real UUID column, which
    # SQLite's type processor rejects outright while postgres coerces it.
    run_pk = _uuid.UUID(job_id)
    try:
        run = db.get(Run, run_pk)
        if not run or run.status != RunStatus.UPLOADING:
            return

        backend = db.get(SnakedispatchBackend, run.backend_id)
        if backend is None:
            logger.error("Backend %s not found for run %s", run.backend_id, job_id)
            raise _RunImportFailed  # noqa: TRY301

        sd_client = client_for_backend(backend)
        wanted = set(run.import_networks or [])
        outputs = sd_client.get_job_outputs(job_id)

        for output in outputs:
            path = str(output.get("path", ""))
            if not path.endswith(".nc") or path not in wanted:
                continue
            try:
                _import_one_output(db, sd_client, run, job_id, path)
            except Exception as exc:
                logger.exception("Failed to import run %s output %s", job_id, path)
                db.rollback()
                raise _RunImportFailed from exc

        _finish_run(db, run_pk, RunStatus.COMPLETED)
    except _RunImportFailed:
        # Already logged with the detail, at the point that knew it.
        _mark_run_failed(db, run_pk, job_id)
    except Exception:
        logger.exception("Import task failed for run %s", job_id)
        _mark_run_failed(db, run_pk, job_id)
    finally:
        db.close()
