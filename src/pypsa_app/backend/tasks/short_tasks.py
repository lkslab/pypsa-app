"""The eight short task bodies: clone, upload, upload from URL, convert,
annotate, seed_figures, seed_comparisons, sync_datasets.

Each body takes the task's payload and returns the JSON-safe data
``execute_task`` stores in the result envelope. A body raises to fail its task.
"""

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import drop_staged_upload
from pypsa_app.backend.models import Project, TaskKind
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.figures.compare_seed import seed_comparisons
from pypsa_app.backend.services.agent.figures.provider import Decider, jev_decider
from pypsa_app.backend.services.agent.figures.rank import RankRequest, rank_and_commit
from pypsa_app.backend.services.agent.llm import (
    decision_model,
    resolve_decision_connection,
)
from pypsa_app.backend.services.charts.sector_annotation import annotate_sectors
from pypsa_app.backend.services.datasets.fetch import fetch_dataset
from pypsa_app.backend.services.networks.store import (
    convert_project_source,
    convert_upload,
    download_upload,
    require_network,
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


def _decision_config() -> ModelConfig:
    """The decision model on the decision connection (chat's until one of
    its own is set), or a refusal naming what is missing."""
    with new_session() as db:
        connection = resolve_decision_connection(db)
        model = decision_model(db)
    if connection is None:
        msg = "no decision connection is configured"
        raise DomainError(msg)
    if model is None:
        msg = "no decision model is configured"
        raise DomainError(msg)
    return ModelConfig(
        model=model,
        api_key=connection.api_key,
        base_url=connection.base_url,
        kind="decision",
    )


def _annotate(payload: dict[str, Any]) -> dict[str, Any]:
    """Classify one record's carriers into sectors with the decision model."""
    path = payload["path"]
    record = require_network(_load_project(payload["project_id"]), path)
    annotation = annotate_sectors(record, _decision_config())
    return {
        "path": path,
        "carriers": len(annotation.sectors),
        "cost": annotation.cost,
        "unsure": list(annotation.unsure),
    }


def _seed_decider() -> tuple[Decider | None, str]:
    """The decision provider a seed asks, or none when no decision model is
    configured: the prior alone seeds then."""
    try:
        return jev_decider(_decision_config()), "jev"
    except DomainError:
        return None, "none"


def _seed_figures(payload: dict[str, Any]) -> dict[str, Any]:
    """Seed one solved record's Results board with the figure ranker."""
    path = payload["path"]
    project = _load_project(payload["project_id"])
    require_network(project, path)
    decider, provider = _seed_decider()
    committed = asyncio.run(
        rank_and_commit(
            RankRequest(
                project_id=project.id,
                mode="seed",
                networks=(path,),
                decider=decider,
                provider=provider,
                trigger=f"network {path} arrived",
                with_inputs=False,
            )
        )
    )
    return {
        "path": path,
        "provider": provider,
        "entries": [str(entry.id) for entry in committed.entries],
        "decision_id": str(committed.decision_id),
    }


def _seed_comparisons(payload: dict[str, Any]) -> dict[str, Any]:
    """Seed one run's Compare board with its fixed comparisons."""
    project = _load_project(payload["project_id"])
    run_id = uuid.UUID(payload["run_id"])
    with new_session() as db:
        entries = seed_comparisons(db, project, run_id)
        return {
            "run_id": str(run_id),
            "entries": [str(entry.id) for entry in entries],
        }


def _sync_datasets(payload: dict[str, Any]) -> dict[str, Any]:
    """Fetch each named dataset version into the store."""
    fetched: dict[str, Any] = {}
    for entry in payload["datasets"]:
        manifest = fetch_dataset(entry["name"], entry.get("version"))
        fetched[manifest.dataset] = {
            "version": manifest.version,
            "origin": manifest.origin,
            "bytes": sum(f.size for f in manifest.files),
        }
    return fetched


TASK_BODIES: dict[TaskKind, TaskBody] = {
    "clone": _clone,
    "upload": _upload,
    "upload_url": _upload_url,
    "convert": _convert,
    "annotate": _annotate,
    "seed_figures": _seed_figures,
    "seed_comparisons": _seed_comparisons,
    "sync_datasets": _sync_datasets,
}
