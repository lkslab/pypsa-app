"""Promoting a produced workdir network file, shared by both promote routes."""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Network, Project, Run
from pypsa_app.backend.services.agent.skills import close_study
from pypsa_app.backend.services.networks.importer import commit_imported_network
from pypsa_app.backend.services.projects.workdir import promote_network


class RunNotInProjectError(DomainError):
    """The run named on a promote is missing or belongs to another project."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("run does not belong to this project")


def promote_project_network(
    db: Session, project: Project, rel_path: str, run_id: uuid.UUID | None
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
    return network
