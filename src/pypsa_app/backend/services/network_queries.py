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

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
    project_coercer,
)
from pypsa_app.backend.models import Network, Permission, User, Visibility
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.permissions import (
    effective_visibility_clause,
    effective_visibility_column,
    has_permission,
    join_project,
)
from pypsa_app.backend.schemas.network import (
    NetworkListMeta,
    NetworkListResponse,
    NetworkResponse,
)
from pypsa_app.backend.services.project_workdir import under_projects_root
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Sequence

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


def _build_network_field_map(user: User, db: Session) -> FieldMap:
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "owner": FieldSpec(
            Network.user_id, lambda s: user.id if s == "me" else username_to_id(s)
        ),
        # The effective one, so the facet selects the rows whose badge says so.
        "visibility": FieldSpec(
            effective_visibility_column(Network), enum_coercer(Visibility)
        ),
        "project": FieldSpec(Network.project_id, project_coercer),
    }


def list_networks_page(
    db: Session, user: User, filters: FilteredListParams
) -> NetworkListResponse:
    """List networks with pagination and filtering, shared by resource and admin routes.

    Skips the visibility filter for NETWORKS_MANAGE_ALL holders.
    """
    # The project is joined for everyone, not just for the visibility filter.
    # The facet reads it, and the loader keeps serialization off a per row query.
    query = join_project(
        select(Network).options(joinedload(Network.owner), joinedload(Network.project)),
        Network,
    )

    visibility_filter = None
    if not has_permission(user, Permission.NETWORKS_MANAGE_ALL):
        visibility_filter = or_(
            Network.user_id == user.id,
            effective_visibility_clause(Network),
        )
        query = query.where(visibility_filter)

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
    owners_query = select(Network.user_id).distinct()
    if visibility_filter is not None:
        owners_query = join_project(owners_query, Network).where(visibility_filter)
    owner_ids = db.scalars(owners_query).all()
    if owner_ids:
        all_owners = db.scalars(select(User).where(User.id.in_(owner_ids))).all()

    return NetworkListResponse(
        data=[NetworkResponse.model_validate(n) for n in networks],
        meta=NetworkListMeta.model_validate(
            {**list_meta(total, filters, len(networks)), "owners": all_owners}
        ),
    )
