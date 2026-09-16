"""Prefect flows for long-running PyPSA operations"""

import logging
import uuid as _uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast

import httpx
from prefect import flow
from prefect.context import FlowRunContext, get_run_context

from pypsa_app.backend.cache import cache
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.schemas.task import TaskResult, TaskResultResponse
from pypsa_app.backend.services.network_import import (
    check_source_suffix,
    commit_imported_network,
    import_network_file,
)
from pypsa_app.backend.services.project_registry import clone_and_register
from pypsa_app.backend.services.statistics import get_plot as get_plot_service
from pypsa_app.backend.services.statistics import (
    get_statistics as get_statistics_service,
)
from pypsa_app.backend.services.statistics import (
    get_statistics_batch as get_statistics_batch_service,
)
from pypsa_app.backend.services.uploads import make_temp_path, stream_to_file_with_limit
from pypsa_app.backend.services.workspace import (
    clone_workspace,
    fail_workspace,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.validation import validate_external_url

logger = logging.getLogger(__name__)


def _flow_run_id() -> str:
    """The running flow's id, which is the task id the client polls with."""
    # Every flow below runs inside a flow run, so both the context and its run
    # are set. The narrowing only keeps the Optionals honest.
    context = get_run_context()
    flow_run = context.flow_run if isinstance(context, FlowRunContext) else None
    return str(flow_run.id) if flow_run is not None else ""


def _execute(name: str, func: Callable[..., Any], **kwargs: Any) -> TaskResult:
    """Execute work with error handling and result formatting"""
    task_id = _flow_run_id()
    with bound(task_id=task_id or None):
        # A fresh subprocess per flow run never ran configure_logging, so
        # nothing app-side would otherwise be correlated or formatted.
        configure_logging(settings.resolved_log_format)
        try:
            data = func(**kwargs)
            # model_dump loses the TypedDict shape. The model's fields are
            # TaskResult's.
            return cast(
                "TaskResult",
                TaskResultResponse(
                    status="success",
                    task_id=task_id,
                    # SQLite stores naive datetimes, so strip tzinfo but always
                    # generate UTC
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
                    "task_id": task_id,
                    "error": str(e),
                    "error_type": type(e).__name__,
                    **kwargs,
                },
            )
            return cast(
                "TaskResult",
                TaskResultResponse(
                    status="error", task_id=task_id, error=sanitize_task_error(e)
                ).model_dump(),
            )


@flow(persist_result=True)
def get_statistics_flow(
    *, record_paths: list[str], statistic: str, parameters: dict[str, Any]
) -> TaskResult:
    """Background flow for statistics generation"""
    func = cache("statistics", ttl=settings.plot_cache_ttl)(get_statistics_service)
    return _execute(
        "Statistics generation",
        func,
        record_paths=record_paths,
        statistic=statistic,
        parameters=parameters,
    )


@flow(persist_result=True)
def get_statistics_batch_flow(
    *, record_paths: list[str], specs: list[dict[str, Any]]
) -> TaskResult:
    """Background flow for several statistics over one network load.

    Uncached as a whole. The service caches each spec individually, so a batch
    that differs by one block still reuses the rest.
    """
    return _execute(
        "Statistics batch",
        get_statistics_batch_service,
        record_paths=record_paths,
        specs=specs,
    )


@flow(persist_result=True)
def get_plot_flow(
    *,
    record_paths: list[str],
    statistic: str,
    plot_type: str,
    parameters: dict[str, Any],
) -> TaskResult:
    """Background flow for plot generation"""
    func = cache("plot", ttl=settings.plot_cache_ttl)(get_plot_service)
    return _execute(
        "Plot generation",
        func,
        record_paths=record_paths,
        statistic=statistic,
        plot_type=plot_type,
        parameters=parameters,
    )


def _import_from_file(
    *, tmp_path: str, original_filename: str, user_id: str, project_id: str
) -> dict[str, Any]:
    """Convert a temp source file into a record and create the DB row."""
    tmp = Path(tmp_path)
    user_uuid = _uuid.UUID(user_id)
    db = new_session()
    try:
        network = import_network_file(
            tmp,
            original_filename,
            user_uuid,
            db,
            project_id=_uuid.UUID(project_id),
        )
        commit_imported_network(db, network)
        db.refresh(network)
        return {
            "network_id": str(network.id),
            "filename": network.filename,
            "size": network.record_size,
        }
    except Exception:
        db.rollback()
        raise
    finally:
        tmp.unlink(missing_ok=True)
        db.close()


def _import_from_url(*, url: str, user_id: str, project_id: str) -> dict[str, Any]:
    url_path = PurePosixPath(httpx.URL(url).path)
    suffix = check_source_suffix(url_path.name)

    validate_external_url(url)

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    tmp = make_temp_path(user_id, suffix)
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
        original_filename=url_path.name,
        user_id=user_id,
        project_id=project_id,
    )


def _clone_workspace_unwinding_pin(
    *, project_id: _uuid.UUID, workflow_url: str, ref: str | None
) -> str:
    """Clone the workflow, recording the failure on the project if it fails.

    `pin_workspace_workflow` commits `workflow_url`/`workflow_ref` before this
    flow is even queued, so nothing else ever clears it once `clone_workspace`
    raises. Cleanup-then-reraise: the caller (`_execute`) formats the error
    response, this first unwinds the pin and leaves the sanitized reason on
    the row (`fail_workspace`), so the workspace reads "failed" to the
    project's status route and the assistant instead of silently untouched.
    """
    try:
        return clone_workspace(
            project_id=project_id, workflow_url=workflow_url, ref=ref
        )
    except Exception as exc:
        with new_session() as db:
            project = db.get(Project, project_id)
            if project is not None:
                fail_workspace(db, project, sanitize_task_error(exc))
        raise


@flow(persist_result=True)
def create_workspace_flow(
    *, project_id: str, workflow_url: str, ref: str | None
) -> TaskResult:
    """Clone and pin a project's workflow in the background."""
    return _execute(
        "Workspace creation",
        _clone_workspace_unwinding_pin,
        project_id=_uuid.UUID(project_id),
        workflow_url=workflow_url,
        ref=ref,
    )


@flow(persist_result=True)
def register_cloned_workflow_flow(
    *, path: str, workflow_url: str, ref: str | None, user_id: str
) -> TaskResult:
    """Clone a workflow into a local directory and register it as a project."""
    return _execute(
        "Project registration",
        clone_and_register,
        path=path,
        workflow_url=workflow_url,
        ref=ref,
        user_id=user_id,
    )


@flow(persist_result=True)
def import_network_from_file_flow(
    *, tmp_path: str, original_filename: str, user_id: str, project_id: str
) -> TaskResult:
    """Import a previously-uploaded network file and create the DB record."""
    return _execute(
        "Network import",
        _import_from_file,
        tmp_path=tmp_path,
        original_filename=original_filename,
        user_id=user_id,
        project_id=project_id,
    )


@flow(persist_result=True)
def import_network_from_url_flow(
    *, url: str, user_id: str, project_id: str
) -> TaskResult:
    """Download a network from ``url`` and import it."""
    return _execute(
        "Network import from URL",
        _import_from_url,
        url=url,
        user_id=user_id,
        project_id=project_id,
    )
