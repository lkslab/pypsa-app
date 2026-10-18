"""The four short task bodies: clone, upload, upload from URL, convert.

Each body takes the task's payload and returns the JSON-safe data
``execute_task`` stores in the result envelope. A body raises to fail its task.
"""

import uuid
from collections.abc import Callable
from typing import Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import drop_staged_upload
from pypsa_app.backend.models import Project, TaskKind
from pypsa_app.backend.services.networks.store import (
    convert_project_source,
    convert_upload,
    download_upload,
)
from pypsa_app.backend.services.projects.workflow import clone_workflow

TaskBody = Callable[[dict[str, Any]], Any]


def _load_project(project_id: str) -> Project:
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        if project is None:
            msg = "Project not found"
            raise DomainError(msg, status_code=404)
        db.expunge(project)
        return project


def _clone(payload: dict[str, Any]) -> str:
    """Clone a project's workflow into its workdir, returning HEAD's sha."""
    return clone_workflow(
        uuid.UUID(payload["project_id"]), payload["url"], payload["ref"]
    )


def _upload(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert a staged upload into a record in the project's `networks/` folder."""
    return convert_upload(_load_project(payload["project_id"]), payload["upload_id"])


def _upload_url(payload: dict[str, Any]) -> dict[str, Any]:
    """Download `url` into its staged upload, then convert it like a file upload."""
    project = _load_project(payload["project_id"])
    upload_id = payload["upload_id"]
    try:
        download_upload(project, upload_id, payload["url"])
    except Exception:
        drop_staged_upload(project, upload_id)
        raise
    return convert_upload(project, upload_id)


def _convert(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert one workdir network file into its record next to it."""
    source_path = payload["source_path"]
    convert_project_source(_load_project(payload["project_id"]), source_path)
    return {"source_path": source_path}


TASK_BODIES: dict[TaskKind, TaskBody] = {
    "clone": _clone,
    "upload": _upload,
    "upload_url": _upload_url,
    "convert": _convert,
}
