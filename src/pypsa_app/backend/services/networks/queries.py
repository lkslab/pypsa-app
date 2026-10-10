"""Network rows: the row delete, and the project-scoped lookups still keyed on a row."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Network

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


def delete_network_and_record(network: Network, db: Session) -> str:
    """Delete a network's row. Returns a status message.

    The records live in the project's workdir, which a project delete removes
    as a whole and an unregister leaves alone, so nothing on disk goes here.
    """
    filename = network.filename
    db.delete(network)
    db.commit()
    return f"Network {filename} removed from database"


def list_project_networks(db: Session, project_id: uuid.UUID) -> list[Network]:
    """The project's networks whose record is still on disk."""
    rows = db.scalars(select(Network).where(Network.project_id == project_id))
    return [n for n in rows if not n.record_missing]


def get_project_network(
    db: Session, project_id: uuid.UUID, network_id: uuid.UUID
) -> Network:
    """A network the project owns whose record is still on disk."""
    network = db.get(Network, network_id)
    if network is None or network.project_id != project_id or network.record_missing:
        msg = "Network not found"
        raise NotFoundError(msg)
    return network


def resolve_figure_networks(
    db: Session, project_id: uuid.UUID, network_ids: list[uuid.UUID]
) -> list[uuid.UUID] | str:
    """The networks a figure bundle cites, checked against the project.

    An empty list is the "custom" sentinel for a figure with no source
    network; otherwise 404 unless every id names a network in the project.
    """
    if not network_ids:
        return "custom"
    require_project_networks(db, project_id, network_ids)
    return network_ids


def require_project_networks(
    db: Session, project_id: uuid.UUID, network_ids: list[uuid.UUID]
) -> None:
    """404 unless every id names a network in the project."""
    found = set(
        db.scalars(
            select(Network.id).where(
                Network.id.in_(network_ids), Network.project_id == project_id
            )
        )
    )
    if any(nid not in found for nid in network_ids):
        msg = "Network not found"
        raise NotFoundError(msg)
