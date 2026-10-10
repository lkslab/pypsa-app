"""Promoting a produced workdir network file, shared by both promote routes.

Networks owns workdir-file promotion; the workdir hands it resolved paths
(`resolve_workdir_file`, `ensure_app_dir`) and never imports back.
"""

import logging
import shutil
import uuid
from pathlib import PurePosixPath

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError, UnsupportedSourceError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.models import Network, Project, Run
from pypsa_app.backend.services.agent.skills import close_study
from pypsa_app.backend.services.networks.importer import (
    check_source_suffix,
    commit_imported_network,
    import_network_file,
)
from pypsa_app.backend.services.networks.uploads import make_temp_path

logger = logging.getLogger(__name__)


class RunNotInProjectError(DomainError):
    """The run named on a promote is missing or belongs to another project."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("run does not belong to this project")


def promote_network(
    db: Session, project: Project, rel_path: str, run: Run | None = None
) -> Network:
    """Promote a workdir network file into a Network row owned by the project.

    Copies the source into a temp path and imports that copy, so the source
    file is never touched. Every promotion is its own network, including a
    second promotion of the same output. The display name comes from the request
    key, not `source.name`: a cache hit resolves to an opaque blob name with
    neither the caller's suffix nor a meaningful filename.
    """
    workdir.require_workdir_writable(db, project)
    source = workdir.resolve_workdir_file(project, rel_path)
    display_name = PurePosixPath(rel_path).name
    try:
        suffix = check_source_suffix(display_name)
    except UnsupportedSourceError as exc:
        msg = f"{exc}, got: {rel_path}"
        raise UnsupportedSourceError(msg) from exc
    tmp = make_temp_path(project.id, suffix)
    shutil.copy(source, tmp)
    try:
        return import_network_file(
            tmp,
            original_filename=display_name,
            path_key=project.id,
            db=db,
            source_run_id=run.id if run else None,
            source_path=rel_path,
            project_id=project.id,
            dest_dir=workdir.ensure_app_dir(project) / "networks",
        )
    finally:
        tmp.unlink(missing_ok=True)


def promote_project_network(
    db: Session,
    project: Project,
    rel_path: str,
    run_id: uuid.UUID | None,
    actor_id: uuid.UUID,
) -> Network:
    """Promote a workdir file into a network, closing its bundle run's study.

    The network and the skill change land in one transaction.
    """
    run = None
    if run_id is not None:
        run = db.get(Run, run_id)
        if run is None or run.project_id != project.id:
            raise RunNotInProjectError
    network = promote_network(db, project, rel_path, run)
    if run is not None:
        close_study(db, run)
    commit_imported_network(db, network)
    db.refresh(network)
    logger.info(
        "Network promoted",
        extra={
            "network_id": str(network.id),
            "project_id": str(project.id),
            "user_id": str(actor_id),
        },
    )
    return network
