"""Celery tasks for long-running PyPSA operations"""

import logging
import uuid as _uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast

import httpx

from pypsa_app.backend.cache import cache
from pypsa_app.backend.database import new_session
from pypsa_app.backend.schemas.task import TaskResult, TaskResultResponse
from pypsa_app.backend.services.explore import get_explore as get_explore_service
from pypsa_app.backend.services.network import (
    import_network_file,
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.services.statistics import BatchSpec
from pypsa_app.backend.services.statistics import get_plot as get_plot_service
from pypsa_app.backend.services.statistics import (
    get_statistics as get_statistics_service,
)
from pypsa_app.backend.services.statistics import (
    get_statistics_batch as get_statistics_batch_service,
)
from pypsa_app.backend.services.workspace import clone_workspace
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.queue import task_app
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.validation import validate_external_url

logger = logging.getLogger(__name__)


def _execute_task(
    self: Any, name: str, func: Callable[..., Any], **kwargs: Any
) -> TaskResult:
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
        result = import_network_file(tmp, original_filename, user_uuid, db)
        network = result.network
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


@task_app.task(bind=True, name="tasks.create_workspace")
def create_workspace_task(
    self: Any, *, project_id: str, workflow_url: str, ref: str | None
) -> TaskResult:
    """Clone and pin a project's workflow in the background."""
    return _execute_task(
        self,
        "Workspace creation",
        clone_workspace,
        project_id=_uuid.UUID(project_id),
        workflow_url=workflow_url,
        ref=ref,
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
