"""Prefect flows for long-running PyPSA operations"""

import asyncio
import logging
import uuid as _uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

from prefect import flow
from prefect.context import FlowRunContext, get_run_context

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import drop_staged_upload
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
from pypsa_app.backend.services.networks.store import (
    convert_project_source,
    convert_upload,
    download_upload,
)
from pypsa_app.backend.services.projects.workflow import clone_workflow
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_task_error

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


def _load_project(project_id: str) -> Project:
    with new_session() as db:
        project = db.get(Project, _uuid.UUID(project_id))
        if project is None:
            msg = "Project not found"
            raise DomainError(msg, status_code=404)
        db.expunge(project)
        return project


def _upload_network(*, project_id: str, upload_id: str) -> dict[str, Any]:
    """Convert a staged upload into a record in the project's `networks/` folder."""
    return convert_upload(_load_project(project_id), upload_id)


def _upload_network_from_url(
    *, project_id: str, upload_id: str, url: str
) -> dict[str, Any]:
    """Download `url` into its staged upload, then convert it like a file upload."""
    project = _load_project(project_id)
    try:
        download_upload(project, upload_id, url)
    except Exception:
        drop_staged_upload(project, upload_id)
        raise
    return convert_upload(project, upload_id)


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
def upload_network_flow(*, project_id: str, upload_id: str) -> TaskResult:
    """Convert an uploaded network file into a record, in the background."""
    return _execute(
        "Network upload",
        _upload_network,
        project_id=project_id,
        upload_id=upload_id,
    )


@flow(persist_result=True)
def upload_network_from_url_flow(
    *, project_id: str, upload_id: str, url: str
) -> TaskResult:
    """Download a network from `url` and convert it into a record."""
    return _execute(
        "Network upload from URL",
        _upload_network_from_url,
        project_id=project_id,
        upload_id=upload_id,
        url=url,
    )


def _convert_network(*, project_id: str, source_path: str) -> dict[str, Any]:
    """Convert one workdir network file into its record, failing into a verdict."""
    convert_project_source(_load_project(project_id), source_path)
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
        # reached a record or a verdict, instead of a completed one. `_execute`
        # already logged the traceback with the subject ids, and Prefect's own
        # state line for the failed run is the accepted second record.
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
        networks = project_networks_payload(project)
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
