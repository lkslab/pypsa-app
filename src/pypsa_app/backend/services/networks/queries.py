"""Network rows: the delete that also takes down an app-owned record, and the
project-scoped lookups still keyed on a row.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.kernel.workdir import under_projects_root
from pypsa_app.backend.models import Network
from pypsa_app.backend.schemas.network import NetworkResponse
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.policy import Access

logger = logging.getLogger(__name__)


def delete_network_and_record(network: Network, db: Session) -> str:
    """Delete a network from the DB and its record. Returns a status message.

    Only a record the app owns is removed, one written under networks_path or
    into a provisioned project workdir. A record inside a directory the user
    registered is left alone and the row goes.
    """
    filename = network.filename
    record_path = Path(network.record_path)
    resolved = record_path.resolve()
    owned = resolved.is_relative_to(
        settings.networks_path.resolve()
    ) or under_projects_root(record_path)

    db.delete(network)
    db.commit()

    if not owned:
        return f"Network {filename} removed from database"

    if record_path.exists():
        try:
            shutil.rmtree(record_path)
        except OSError as e:  # PermissionError is one
            logger.warning("DB deleted but record remains for %s: %s", filename, e)
        else:
            logger.info("Deleted network record: %s", record_path)
            return f"Network {filename} deleted successfully"

    return f"Network {filename} removed from database (file cleanup may be needed)"


def network_response(network: Network, access: Access) -> NetworkResponse:
    """A network's response, stamped with the access it was resolved under.

    The role is always resolved by the caller. The check below is defensive.
    """
    role = access.role
    if role is None:  # pragma: no cover - defensive
        msg = "network_response called without a resolved role"
        raise AssertionError(msg)
    return NetworkResponse(
        id=network.id,
        created_at=network.created_at,
        update_history=network.update_history,
        filename=network.filename,
        record_size=network.record_size,
        record_missing=network.record_missing,
        name=network.name,
        dimensions=network.dimensions,
        components_count=network.components_count,
        meta=network.meta,
        facets=network.facets,
        rename_note=network.rename_note,
        source_run_id=network.source_run_id,
        project_id=network.project_id,
        effective_role=role,
        tags=network.tags,
    )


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
