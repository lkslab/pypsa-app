"""Listing, filtering, and deleting network rows.

Read/delete side of the network service: the paginated listing shared by the
resource and admin routes, and the delete that also takes down an app-owned
record.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    project_coercer,
)
from pypsa_app.backend.kernel.workdir import under_projects_root
from pypsa_app.backend.models import Network, Project, User
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.policy import Access, effective_role, visible_projects_clause
from pypsa_app.backend.schemas.network import (
    NetworkListMeta,
    NetworkListResponse,
    NetworkResponse,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from sqlalchemy import Select
    from sqlalchemy.orm import Session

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


def readable_record_path(network: Network) -> Path:
    """The network's record directory, refused as 404 once it is gone from disk."""
    if network.record_missing:
        msg = "Network record not found"
        raise NotFoundError(msg)
    return Path(network.record_path)


def apply_network_update(db: Session, network: Network, name: str | None) -> Network:
    """Apply a network update and commit it. A ``None`` field is left alone."""
    if name is not None:
        network.name = name
    db.commit()
    db.refresh(network)
    return network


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


def _build_network_field_map() -> FieldMap:
    return {
        "project": FieldSpec(Network.project_id, project_coercer),
    }


def _list_networks(
    db: Session, user: User, filters: FilteredListParams, *, restrict: bool
) -> NetworkListResponse:
    """The query and response shared by the ordinary and admin network lists.

    ``restrict=True`` scopes to ``visible_projects_clause``. The admin route
    passes ``False`` to see every row, each still stamped with the caller's
    own resolved role.
    """
    visible_enabled = settings.sharing_instance_visible_enabled
    query: Select[tuple[Network]] = (
        select(Network)
        .options(joinedload(Network.project).selectinload(Project.members))
        .join(Project, Network.project_id == Project.id)
    )

    if restrict:
        query = query.where(
            visible_projects_clause(user, instance_visible_enabled=visible_enabled)
        )

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _build_network_field_map(),
        text_fields=(Network.filename, Network.name),
    )

    networks_query, total = apply_pagination(
        query,
        Network,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "name", "filename", "record_size"},
    )
    networks = db.scalars(networks_query).all()

    return NetworkListResponse(
        data=[
            network_response(
                n,
                effective_role(
                    user, n.project, instance_visible_enabled=visible_enabled
                ),
            )
            for n in networks
        ],
        meta=NetworkListMeta.model_validate(list_meta(total, filters, len(networks))),
    )


def list_networks_page(
    db: Session, user: User, filters: FilteredListParams
) -> NetworkListResponse:
    """List the networks visible to ``user``, memberships plus instance-visible
    projects, the same universe as ``list_projects_page``. An admin's ordinary
    list looks exactly like a member's, with no bypass."""
    return _list_networks(db, user, filters, restrict=True)


def list_all_networks_page(
    db: Session, admin: User, filters: FilteredListParams
) -> NetworkListResponse:
    """List every network, for the admin management route alone.

    Distinct from ``list_networks_page``, this is the one place a caller's
    reach isn't bounded by ``visible_projects_clause``, gated instead by the
    ``PROJECTS_MANAGE_ALL`` permission at the route.
    """
    return _list_networks(db, admin, filters, restrict=False)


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


def get_project_networks(
    db: Session, project_id: uuid.UUID, network_ids: list[str]
) -> list[Network]:
    """`get_project_network` for each id, in order; a malformed id is not found."""
    try:
        uuids = [uuid.UUID(network_id) for network_id in network_ids]
    except ValueError as e:
        msg = "Network not found"
        raise NotFoundError(msg) from e
    return [get_project_network(db, project_id, network_id) for network_id in uuids]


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
