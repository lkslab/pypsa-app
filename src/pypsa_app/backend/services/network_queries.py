"""Listing, filtering, and deleting network rows.

Read/delete side of the network service: the paginated listing shared by the
resource and admin routes, and the delete that also takes down an app-owned
record.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    name_to_id,
    project_coercer,
)
from pypsa_app.backend.models import Network, Project, User
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.policy import Access, effective_role, visible_projects_clause
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.network import (
    NetworkListMeta,
    NetworkListResponse,
    NetworkResponse,
)
from pypsa_app.backend.services.project_workdir import under_projects_root
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Sequence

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


def network_response(network: Network, access: Access) -> NetworkResponse:
    """A network's response, stamped with the access it was resolved under.

    ``access.role`` is only ``None`` before a caller has cleared a network
    dependency at all, which never happens here: every call site first
    resolved (or itself is) the access that let it reach this network.
    """
    role = access.role
    if role is None:  # pragma: no cover - defensive, see docstring above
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
        owner=UserPublicResponse.model_validate(network.owner),
        source_run_id=network.source_run_id,
        project_id=network.project_id,
        effective_role=role,
        tags=network.tags,
    )


def _build_network_field_map(user: User, db: Session) -> FieldMap:
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "owner": FieldSpec(
            Network.user_id, lambda s: user.id if s == "me" else username_to_id(s)
        ),
        "project": FieldSpec(Network.project_id, project_coercer),
    }


def _list_networks(
    db: Session, user: User, filters: FilteredListParams, *, restrict: bool
) -> NetworkListResponse:
    """The query and response shared by the ordinary and admin network lists.

    ``restrict`` scopes to ``visible_projects_clause`` for the ordinary list;
    the admin list passes ``False`` to see every row, still stamping each with
    the admin's own resolved role.
    """
    query: Select[tuple[Network]] = (
        select(Network)
        .options(
            joinedload(Network.owner),
            joinedload(Network.project).selectinload(Project.members),
        )
        .join(Project, Network.project_id == Project.id)
    )

    if restrict:
        query = query.where(visible_projects_clause(user))

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _build_network_field_map(user, db),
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

    # Owners of every matching network, not just the current page — the filter
    # dropdown has to offer names the user cannot currently see.
    all_owners: Sequence[User] = []
    owners_query = (
        select(Network.user_id)
        .distinct()
        .join(Project, Network.project_id == Project.id)
    )
    if restrict:
        owners_query = owners_query.where(visible_projects_clause(user))
    owner_ids = db.scalars(owners_query).all()
    if owner_ids:
        all_owners = db.scalars(select(User).where(User.id.in_(owner_ids))).all()

    return NetworkListResponse(
        data=[network_response(n, effective_role(user, n.project)) for n in networks],
        meta=NetworkListMeta.model_validate(
            {**list_meta(total, filters, len(networks)), "owners": all_owners}
        ),
    )


def list_networks_page(
    db: Session, user: User, filters: FilteredListParams
) -> NetworkListResponse:
    """List the networks visible to ``user``: memberships plus instance-visible
    projects, same universe as ``list_projects_page``. No admin bypass: an
    admin's ordinary list looks exactly like a member's."""
    return _list_networks(db, user, filters, restrict=True)


def list_all_networks_page(
    db: Session, admin: User, filters: FilteredListParams
) -> NetworkListResponse:
    """List every network, for the admin management route alone.

    Distinct from ``list_networks_page``: this is the one place a caller's
    reach is not bounded by ``visible_projects_clause``, gated instead by the
    ``PROJECTS_MANAGE_ALL`` permission at the route.
    """
    return _list_networks(db, admin, filters, restrict=False)
