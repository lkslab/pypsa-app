from __future__ import annotations

import contextlib
import hashlib
import logging
import shutil
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict

import pandas as pd
import pypsa
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.api.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.cache import get_network_cache
from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
)
from pypsa_app.backend.models import Network, Permission, User, Visibility
from pypsa_app.backend.permissions import has_permission
from pypsa_app.backend.schemas.network import (
    NetworkListMeta,
    NetworkListResponse,
    NetworkResponse,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.serializers import is_nonfinite_float, sanitize_metadata
from pypsa_app.backend.utils.validation import validate_path


class NetworkDbInfo(TypedDict):
    """Network metadata extracted for database storage, mirroring model fields."""

    name: str
    dimensions: dict[str, Any]
    components_count: dict[str, int]
    meta: dict[str, Any]
    facets: dict[str, Any] | None


class ComponentPage(TypedDict):
    """One page of a component's static table, as ComponentDataResponse expects."""

    component: str
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


# HDF5 keeps process-global state and is not thread-safe, so two sync routes
# loading netCDF files on the threadpool at once abort the process. One load at a
# time. Reading an already-loaded network is pure pandas and stays concurrent.
# ponytail: one global lock, per-file locks only if load contention shows up.
_netcdf_load_lock = threading.Lock()


_MATPLOTLIB_COLOR_SHORTHANDS = {
    "b": "blue",
    "g": "green",
    "r": "red",
    "c": "cyan",
    "m": "magenta",
    "y": "yellow",
    "k": "black",
    "w": "white",
}


def _sanitize_carriers_inplace(n: pypsa.Network) -> None:
    """Add missing carriers, assign colors, and spell the colors for Plotly.

    Plotly.js does not accept matplotlib's single-character shorthands.
    """
    n.c.carriers.add_missing_carriers()
    n.c.carriers.assign_colors()
    # TODO-framework should be moved to obj.sanitize
    carriers = n.c.carriers.static
    if "color" in carriers.columns:
        carriers["color"] = carriers["color"].replace(_MATPLOTLIB_COLOR_SHORTHANDS)


def make_temp_path(user_id: uuid.UUID | str) -> Path:
    """Allocate a user-scoped temp path for an incoming network file."""
    user_dir = settings.networks_path / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir / f"_upload_{uuid.uuid4().hex}.tmp"


def stream_to_file_with_limit(
    chunks: Iterable[bytes], dest: Path, max_bytes: int
) -> int:
    """Stream chunks to file, raise `ValueError` if `max_bytes` exceeded."""
    bytes_written = 0
    with dest.open("wb") as f:
        for chunk in chunks:
            if not chunk:
                continue
            bytes_written += len(chunk)
            if bytes_written > max_bytes:
                msg = f"File too large. Maximum: {settings.max_upload_size_mb} MB"
                raise ValueError(msg)
            f.write(chunk)
    return bytes_written


def load_network(file_path: Path, *, use_cache: bool = True) -> pypsa.Network:
    """Load a netCDF network, from cache when it is there.

    Both services load this way, so it lives here rather than being written out
    twice. The second cache read is not redundant: a request that queued on the
    lock may find the file loaded by the one that held it, which turns the wait
    into a hit instead of a duplicate load.
    """
    if use_cache and (cached := get_network_cache().get(file_path)):
        return cached

    with _netcdf_load_lock:
        if use_cache and (cached := get_network_cache().get(file_path)):
            return cached
        network = pypsa.Network(file_path)
        logger.debug(
            "Successfully loaded network from file",
            extra={"file_path": str(file_path), "use_cache": use_cache},
        )
        if use_cache:
            get_network_cache().set(file_path, network)
        return network


class NetworkService:
    """Service for PyPSA network operations (handles single networks)"""

    def __init__(self, file_path: Path | str, use_cache: bool = True) -> None:
        """Load the network at ``file_path``.

        A path, never an already-loaded network: file_path is then always set,
        so get_file_size cannot fail depending on how the service was built.
        """
        self.file_path = validate_path(Path(file_path), must_exist=True)
        self.n = load_network(self.file_path, use_cache=use_cache)

    def sanitize_carriers_inplace(self) -> None:
        """Fill in missing carriers and colors before plotting.

        Writes to the network, which is the cached object other readers share.
        Safe because it only fills in what was absent and is idempotent, but it
        is a write, hence the name.
        """
        _sanitize_carriers_inplace(self.n)

    def extract_database_info(self) -> NetworkDbInfo:
        """Extract network metadata for database storage.

        Mirrors Network model field order.
        """
        facets: dict[str, Any] = {}
        if carriers := self._extract_carriers(self.n):
            facets["carriers"] = carriers
        if countries := self._extract_countries(self.n):
            facets["countries"] = countries

        return {
            "name": self.n.name,
            "dimensions": self._extract_dimensions(self.n),
            "components_count": {
                c.name: int(len(c))
                for c in self.n.components
                if not c.name.endswith("Type")
            },
            "meta": sanitize_metadata(dict(self.n.meta)) if self.n.meta else {},
            "facets": facets or None,
        }

    @staticmethod
    def _extract_dimension(idx: pd.Index) -> dict[str, Any]:
        """Extract count, start, end, freq for a single dimension index."""
        info: dict[str, Any] = {"count": len(idx)}
        if len(idx) > 0:
            info["start"] = pd.Timestamp(idx[0]).isoformat()
            info["end"] = pd.Timestamp(idx[-1]).isoformat()
        if len(idx) >= 3:  # noqa: PLR2004
            with contextlib.suppress(ValueError, TypeError):
                info["freq"] = pd.infer_freq(idx)
        return info

    @classmethod
    def _extract_dimensions(cls, network: pypsa.Network) -> dict[str, Any]:
        """Extract dimensions payload for timesteps, periods, scenarios."""
        snapshots = network.snapshots
        if isinstance(snapshots, pd.MultiIndex):
            level = "timestep" if "timestep" in snapshots.names else snapshots.names[-1]
            timesteps_idx = snapshots.get_level_values(level).unique()
        else:
            timesteps_idx = snapshots

        return {
            "timesteps": cls._extract_dimension(timesteps_idx),
            "periods": cls._extract_dimension(
                pd.Index(network.investment_periods),
            ),
            "scenarios": cls._extract_dimension(
                pd.Index(network.scenarios),
            ),
        }

    @staticmethod
    def _extract_carriers(network: pypsa.Network) -> dict[str, dict]:
        """Extract bus carrier information from the network"""
        buses = network.c.buses.static
        carriers_df = network.c.carriers.static
        carriers = {}
        for carrier_name in buses.carrier.unique():
            carrier_info = {}
            if carrier_name in carriers_df.index:
                carrier_info = {
                    k: v
                    for k, v in carriers_df.loc[carrier_name].to_dict().items()
                    if not is_nonfinite_float(v)
                }
            carriers[carrier_name] = carrier_info

        return carriers

    @staticmethod
    def _extract_countries(network: pypsa.Network) -> list[str]:
        """Extract unique countries from the network buses"""
        buses = network.c.buses.static
        if not len(buses) or "country" not in buses.columns:
            return []

        countries = buses["country"].dropna().unique()
        return sorted(countries)

    def component_page(  # noqa: PLR0913
        self,
        component_name: str,
        *,
        offset: int,
        limit: int,
        sort_by: str | None = None,
        sort_dir: Literal["asc", "desc"] = "asc",
        search: str | None = None,
        name_eq: str | None = None,
    ) -> ComponentPage:
        """One page of a component's static table, filtered and sorted.

        Raises KeyError for unknown components, the route maps that to 404.
        """
        df = self.n.components[component_name].static

        # Exact index lookup, for callers that know the element name (the inspector).
        if name_eq is not None:
            df = df[df.index.astype(str) == name_eq]

        if search:
            # Might wanna add optional regex search at some point
            mask = (
                df.astype(str)
                .apply(
                    lambda col: col.str.contains(
                        search, case=False, regex=False, na=False
                    )
                )
                .any(axis=1)
            )
            df = df[mask]

        total = len(df)

        if sort_by and sort_by in df.columns:
            df = df.sort_values(sort_by, ascending=(sort_dir == "asc"))

        page = df.iloc[offset : offset + limit]

        data = []
        for _, row in page.iterrows():
            data.append(
                [None if is_nonfinite_float(v) else v for v in row.tolist()]
            )

        return {
            "component": component_name,
            "columns": list(page.columns),
            "dtypes": {col: str(dtype) for col, dtype in page.dtypes.items()},
            "index": [str(i) for i in page.index],
            "data": data,
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    def get_file_size(self) -> int:
        """Get file size in bytes"""
        return self.file_path.stat().st_size


class NetworkCollectionService:
    """Service for PyPSA network collection operations (handles multiple networks)"""

    def __init__(
        self, file_paths: list[Path] | list[str], use_cache: bool = True
    ) -> None:
        """Initialize service by loading networks and creating a collection"""
        file_paths = [Path(p) for p in file_paths]
        names = self._generate_unique_names_from_paths(file_paths)

        networks = {}
        for file_path, name in zip(file_paths, names, strict=True):
            validated = validate_path(file_path, must_exist=True)
            networks[name] = load_network(validated, use_cache=use_cache)

        self.n = pypsa.NetworkCollection(
            list(networks.values()), index=list(networks.keys())
        )

    def sanitize_carriers_inplace(self) -> None:
        """Fill in carriers and colors on every member, in place.

        Same caveat as the single-network version: these are cached objects.
        """
        for network in self.n.networks:
            _sanitize_carriers_inplace(network)

    @staticmethod
    def _generate_unique_names_from_paths(file_paths: list[Path]) -> list[str]:
        """Generate unique names for networks based on file paths"""
        names: list[str] = []
        for path in file_paths:
            # Use filename without extension as name
            name = path.stem
            # Handle duplicates by prepending parent directory
            if name in names:
                name = f"{path.parent.name}_{name}"
            # Index suffix as last resort so no network is silently dropped
            candidate = name
            suffix = 2
            while candidate in names:
                candidate = f"{name}_{suffix}"
                suffix += 1
            names.append(candidate)
        return names


def _calculate_file_hash(file_path: Path) -> str:
    """Calculate SHA256 hash of a file."""
    sha256_hash = hashlib.sha256()
    with file_path.open("rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


def _apply_network_metadata(network: Network, file_path: Path, file_hash: str) -> None:
    """Read the file at file_path and copy its metadata onto network."""
    service = NetworkService(file_path, use_cache=False)
    info = service.extract_database_info()
    network.file_hash = file_hash
    network.file_size = service.get_file_size()
    network.name = info["name"]
    network.dimensions = info["dimensions"]
    network.components_count = info["components_count"]
    network.meta = info["meta"]
    network.facets = info["facets"]
    # SQLite stores naive datetimes; strip tzinfo but always generate UTC.
    network.update_history = [
        *(network.update_history or []),
        datetime.now(UTC).replace(tzinfo=None).isoformat(),
    ]


class NetworkPermissionError(ValueError):
    """The caller may not import networks.

    A ValueError rather than the builtin PermissionError, which is an OSError
    and so gets sanitized into "A file system error occurred" before the user
    ever sees the real reason.
    """


def import_network_file(  # noqa: PLR0913
    file_path: Path,
    original_filename: str,
    user_id: uuid.UUID,
    db: Session,
    source_run_id: uuid.UUID | None = None,
    visibility: Visibility = Visibility.PRIVATE,
    *,
    source_path: str | None = None,
) -> Network:
    """Import a network file and create a DB record. The file is moved into data_dir."""
    user = db.get(User, user_id)
    if not user or not has_permission(user, Permission.NETWORKS_MODIFY):
        msg = "User does not have permission to import networks"
        raise NetworkPermissionError(msg)

    file_hash = _calculate_file_hash(file_path)

    existing = db.scalars(
        select(Network).where(
            Network.user_id == user_id, Network.file_hash == file_hash
        )
    ).first()
    if existing:
        file_path.unlink(missing_ok=True)
        return existing

    # Store as data_dir/{user_id}/{network_id}.nc so files cannot collide.
    network_id = uuid.uuid4()
    user_dir = settings.networks_path / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    dest = user_dir / f"{network_id}.nc"
    shutil.move(str(file_path), str(dest))

    network = Network(
        user_id=user_id,
        source_run_id=source_run_id,
        visibility=visibility,
        filename=original_filename,
        file_path=str(dest),
        source_path=source_path,
    )
    _apply_network_metadata(network, dest, file_hash)
    db.add(network)
    db.flush()
    return network


def load_network_service(
    file_paths: list[str] | list[Path], use_cache: bool = True
) -> NetworkService | NetworkCollectionService:
    """One path gets a NetworkService, several get a NetworkCollectionService."""
    if len(file_paths) == 1:
        return NetworkService(file_paths[0], use_cache=use_cache)
    return NetworkCollectionService(file_paths, use_cache=use_cache)


def delete_network_and_file(network: Network, db: Session) -> str:
    """Delete a network from the DB and its file. Returns a status message.

    Every network file is moved into data_dir at import, so the app owns all of
    them and there is no case where the row goes and the file stays.
    """
    filename = network.filename
    file_path = Path(network.file_path)

    db.delete(network)
    db.commit()

    if file_path.exists():
        try:
            file_path.unlink()
        except OSError as e:  # PermissionError is one
            logger.warning("DB deleted but file remains for %s: %s", filename, e)
        else:
            logger.info("Deleted network file: %s", file_path)
            return f"Network {filename} deleted successfully"

    return f"Network {filename} removed from database (file cleanup may be needed)"


def _build_network_field_map(user: User, db: Session) -> FieldMap:
    username_to_id = name_to_id(db, User, "username", "user")
    return {
        "owner": FieldSpec(
            Network.user_id, lambda s: user.id if s == "me" else username_to_id(s)
        ),
        "visibility": FieldSpec(Network.visibility, enum_coercer(Visibility)),
    }


def list_networks_page(
    db: Session, user: User, filters: FilteredListParams
) -> NetworkListResponse:
    """List networks with pagination and filtering, shared by resource and admin routes.

    Skips the visibility filter for NETWORKS_MANAGE_ALL holders.
    """
    query = select(Network).options(joinedload(Network.owner))

    visibility_filter = None
    if not has_permission(user, Permission.NETWORKS_MANAGE_ALL):
        visibility_filter = or_(
            Network.user_id == user.id,
            Network.visibility == Visibility.PUBLIC,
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
        allowed_sort_fields={"created_at", "name", "filename", "file_size"},
    )
    networks = db.scalars(networks_query).all()

    # Owners of every matching network, not just the current page — the filter
    # dropdown has to offer names the user cannot currently see.
    all_owners: Sequence[User] = []
    owners_query = select(Network.user_id).distinct()
    if visibility_filter is not None:
        owners_query = owners_query.where(visibility_filter)
    owner_ids = db.scalars(owners_query).all()
    if owner_ids:
        all_owners = db.scalars(select(User).where(User.id.in_(owner_ids))).all()

    return NetworkListResponse(
        data=[NetworkResponse.model_validate(n) for n in networks],
        meta=NetworkListMeta.model_validate(
            {**list_meta(total, filters, len(networks)), "owners": all_owners}
        ),
    )
