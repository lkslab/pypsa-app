"""Prefect flows for long-running PyPSA operations"""

import asyncio
import logging
import uuid as _uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, cast

import httpx
from prefect import flow
from prefect.context import FlowRunContext, get_run_context

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.schemas.task import TaskResult, TaskResultResponse
from pypsa_app.backend.services.agent.turn_spec import (
    exec_payload,
    live_run_id,
    project_networks_payload,
)
from pypsa_app.backend.services.figures.bundles import (
    FigureBundleError,
    regenerate_bundle,
)
from pypsa_app.backend.services.networks.importer import (
    check_source_suffix,
    commit_imported_network,
    import_network_file,
)
from pypsa_app.backend.services.networks.store import convert_project_source
from pypsa_app.backend.services.networks.uploads import make_temp_path
from pypsa_app.backend.services.projects.workflow import clone_workflow
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_task_error
from pypsa_app.backend.utils.uploads import stream_to_file_with_limit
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
                ).model_dump(mode="json"),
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
                ).model_dump(mode="json"),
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
            "rename_note": network.rename_note,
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


@flow(persist_result=True)
def clone_workflow_flow(*, project_id: str, url: str, ref: str | None) -> TaskResult:
    """Clone a project's workflow into its workdir in the background."""
    return _execute(
        "Workflow clone",
        clone_workflow,
        project_id=_uuid.UUID(project_id),
        url=url,
        ref=ref,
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


def _convert_network(*, project_id: str, source_path: str) -> dict[str, Any]:
    """Convert one workdir network file into its record, failing into a verdict."""
    with new_session() as db:
        project = db.get(Project, _uuid.UUID(project_id))
        if project is None:
            msg = "Project not found"
            raise DomainError(msg, status_code=404)
        convert_project_source(project, source_path)
    return {"source_path": source_path}


@flow(persist_result=True)
def convert_network_flow(*, project_id: str, source_path: str) -> TaskResult:
    """Convert a project's network file into a record next to it, in the background."""
    result = _execute(
        "Network conversion",
        _convert_network,
        project_id=project_id,
        source_path=source_path,
    )
    if result["status"] != "success":
        # Fail the run so the queueing side sees a conversion that never
        # reached a record or a verdict, instead of a completed one.
        raise RuntimeError(result.get("error") or "Network conversion failed")
    return result


def _regenerate_figure(
    *, project_id: str, figure_id: str, user_id: str
) -> dict[str, Any]:
    """Rerun a figure bundle's script and re-validate its output.

    Synchronous, driving the async service with ``asyncio.run``: a flow's own
    task runs in a plain thread, not an event loop.
    """
    exec_config = exec_payload()
    if exec_config is None:
        msg = "Code execution is disabled on this instance"
        raise FigureBundleError(msg)
    with new_session() as db:
        project = db.get(Project, _uuid.UUID(project_id))
        if project is None:
            msg = "Project not found"
            raise DomainError(msg, status_code=404)
        networks = project_networks_payload(db, project.id)
        live_id = live_run_id(db, project.id)
    meta = asyncio.run(
        regenerate_bundle(
            project,
            figure_id,
            user_id=user_id,
            exec_config=exec_config,
            networks=networks,
            live_run_id=live_id,
        )
    )
    return meta.model_dump(mode="json")


@flow(persist_result=True)
def regenerate_figure_flow(
    *, project_id: str, figure_id: str, user_id: str
) -> TaskResult:
    """Rerun a figure bundle's script in the background, the human pill's path."""
    return _execute(
        "Figure regeneration",
        _regenerate_figure,
        project_id=project_id,
        figure_id=figure_id,
        user_id=user_id,
    )
