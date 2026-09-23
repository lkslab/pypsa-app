"""Statistics over the project's networks for the agent's network analyst.

The analyst reads a network by id through the app, never through the
sandbox: the record is built into a pypsa network in-process and its
`n.statistics` answer per spec, the same door the public statistics route
uses, minus the Prefect task. Caps keep an answer within what a model can
carry; a spec past them is refused per key with what to change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Network
from pypsa_app.backend.schemas.statistics import MAX_AGENT_STATISTICS_NETWORKS
from pypsa_app.backend.services.networks.statistics import (
    BatchSpec,
    get_statistics_batch,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

# A serialized frame past these is more than a turn can carry: the analyst
# is told to resample or group coarser instead.
MAX_STATISTIC_COLUMNS = 4000
MAX_STATISTIC_ROWS = 400


class NetworkNotFoundError(DomainError):
    """Unknown id, or a network of another project: one message for both."""

    status_code = 404


def project_network(db: Session, project: Project, network_id: uuid.UUID) -> Network:
    """The project's network with this id, with a record on disk."""
    network = db.get(Network, network_id)
    if network is None or network.project_id != project.id:
        msg = "Network not found"
        raise NetworkNotFoundError(msg)
    if network.record_missing:
        msg = "Network record not found"
        raise NetworkNotFoundError(msg)
    return network


def _too_large(frame: dict[str, Any]) -> str | None:
    columns = len(frame.get("columns") or [])
    rows = len(frame.get("index") or [])
    if columns > MAX_STATISTIC_COLUMNS:
        return (
            f"{columns} columns is more than the {MAX_STATISTIC_COLUMNS} an answer "
            "can carry; pass resample ('3h' or 'D') for a per-snapshot statistic"
        )
    if rows > MAX_STATISTIC_ROWS:
        return (
            f"{rows} rows is more than the {MAX_STATISTIC_ROWS} an answer can carry; "
            "group coarser (groupby='carrier') or narrow with bus_carrier"
        )
    return None


def agent_network_statistics(
    db: Session,
    project: Project,
    network_ids: list[uuid.UUID],
    specs: list[BatchSpec],
) -> dict[str, dict[str, Any]]:
    """`get_statistics_batch` over the project's networks, capped per key.

    Every id must name a network of `project`; a foreign or unknown one is a
    404 for the whole request, so nothing leaks about other projects. At
    most `MAX_AGENT_STATISTICS_NETWORKS` (the schema enforces it too).
    """
    if len(network_ids) > MAX_AGENT_STATISTICS_NETWORKS:
        msg = f"at most {MAX_AGENT_STATISTICS_NETWORKS} networks per call"
        raise NetworkNotFoundError(msg, status_code=422)
    networks = [project_network(db, project, network_id) for network_id in network_ids]
    results = get_statistics_batch([n.record_path for n in networks], specs)
    capped: dict[str, dict[str, Any]] = {}
    for key, result in results.items():
        frame = result.get("ok")
        problem = _too_large(frame) if isinstance(frame, dict) else None
        capped[key] = {"error": problem} if problem else result
    return capped
