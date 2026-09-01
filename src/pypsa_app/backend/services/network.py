from __future__ import annotations

import contextlib
import logging
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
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
    project_coercer,
)
from pypsa_app.backend.models import Network, Permission, User, Visibility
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
from pypsa_app.backend.services.record import (
    SUPPORTED_SOURCE_SUFFIXES,
    RecordError,
    build_network,
    load_source_network,
    record_size,
    write_network_record,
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

# Listed in error messages, so the user is told what the app does accept.
_ACCEPTED_SUFFIXES = ", ".join(sorted(SUPPORTED_SOURCE_SUFFIXES))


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


def check_source_suffix(filename: str) -> str:
    """The ingest suffix of ``filename``, lowercased, or a `ValueError`.

    pypsa picks its reader off the file name, so the suffix has to survive the
    trip through a temp path — and it matches it case-sensitively, hence the
    lowercasing here rather than at the comparison.
    """
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"Only {_ACCEPTED_SUFFIXES} files are accepted"
        raise ValueError(msg)
    return suffix


def make_temp_path(user_id: uuid.UUID | str, suffix: str) -> Path:
    """Allocate a user-scoped temp path for an incoming network file.

    Keeps ``suffix`` so that pypsa, which dispatches on the file name, reads the
    temp copy with the same reader it would have used on the original.
    """
    user_dir = settings.networks_path / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir / f"_upload_{uuid.uuid4().hex}{suffix.lower()}"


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


def load_network(record_path: Path, *, use_cache: bool = True) -> pypsa.Network:
    """Build the network stored at ``record_path``, from cache when it is there.

    Both services load this way, so it lives here rather than being written out
    twice. Records are parquet, so concurrent builds need no lock; the LRU only
    saves the repeated work.
    """
    if use_cache and (cached := get_network_cache().get(record_path)):
        return cached

    network = build_network(record_path)
    logger.debug(
        "Successfully built network from record",
        extra={"record_path": str(record_path), "use_cache": use_cache},
    )
    if use_cache:
        get_network_cache().set(record_path, network)
    return network


def extract_network_info(n: pypsa.Network) -> NetworkDbInfo:
    """Metadata for the database row, read off an in-memory network.

    Called on the network the import just converted, so ingest never opens the
    record it has only that second written.
    """
    facets: dict[str, Any] = {}
    if carriers := _extract_carriers(n):
        facets["carriers"] = carriers
    if countries := _extract_countries(n):
        facets["countries"] = countries

    return {
        "name": n.name,
        "dimensions": _extract_dimensions(n),
        "components_count": {
            c.name: len(c) for c in n.components if not c.name.endswith("Type")
        },
        "meta": sanitize_metadata(dict(n.meta)) if n.meta else {},
        "facets": facets or None,
    }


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


def _extract_dimensions(network: pypsa.Network) -> dict[str, Any]:
    """Extract dimensions payload for timesteps, periods, scenarios."""
    snapshots = network.snapshots
    if isinstance(snapshots, pd.MultiIndex):
        level = "timestep" if "timestep" in snapshots.names else snapshots.names[-1]
        timesteps_idx = snapshots.get_level_values(level).unique()
    else:
        timesteps_idx = snapshots

    return {
        "timesteps": _extract_dimension(timesteps_idx),
        "periods": _extract_dimension(pd.Index(network.investment_periods)),
        "scenarios": _extract_dimension(pd.Index(network.scenarios)),
    }


def _extract_carriers(network: pypsa.Network) -> dict[str, dict[str, Any]]:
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


def _extract_countries(network: pypsa.Network) -> list[str]:
    """Extract unique countries from the network buses"""
    buses = network.c.buses.static
    if not len(buses) or "country" not in buses.columns:
        return []

    countries = buses["country"].dropna().unique()
    return sorted(countries)


class NetworkService:
    """Service for PyPSA network operations (handles single networks)"""

    def __init__(self, record_path: Path | str, *, use_cache: bool = True) -> None:
        """Build the network stored in the record directory at ``record_path``.

        A path, never an already-loaded network: record_path is then always set,
        so get_record_size cannot fail depending on how the service was built.
        """
        self.record_path = validate_path(Path(record_path), must_exist=True)
        self.n = load_network(self.record_path, use_cache=use_cache)

    def sanitize_carriers_inplace(self) -> None:
        """Fill in missing carriers and colors before plotting.

        Writes to the network, which is the cached object other readers share.
        Safe because it only fills in what was absent and is idempotent, but it
        is a write, hence the name.
        """
        _sanitize_carriers_inplace(self.n)

    def extract_database_info(self) -> NetworkDbInfo:
        """Extract network metadata for database storage."""
        return extract_network_info(self.n)

    def component_page(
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
            data.append([None if is_nonfinite_float(v) else v for v in row.tolist()])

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

    def get_record_size(self) -> int:
        """Bytes the record directory occupies on disk."""
        return record_size(self.record_path)


class NetworkCollectionService:
    """Service for PyPSA network collection operations (handles multiple networks)"""

    def __init__(
        self, record_paths: list[Path] | list[str], *, use_cache: bool = True
    ) -> None:
        """Initialize service by loading networks and creating a collection"""
        record_paths = [Path(p) for p in record_paths]
        names = self._generate_unique_names_from_paths(record_paths)

        networks = {}
        for record_path, name in zip(record_paths, names, strict=True):
            validated = validate_path(record_path, must_exist=True)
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
    def _generate_unique_names_from_paths(record_paths: list[Path]) -> list[str]:
        """Generate unique names for networks based on their record paths"""
        names: list[str] = []
        for path in record_paths:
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


def _apply_network_info(network: Network, info: NetworkDbInfo) -> None:
    """Copy extracted metadata onto a row and stamp the update history."""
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
    project_id: uuid.UUID | None = None,
    dest_dir: Path | None = None,
) -> Network:
    """Convert the source file at ``file_path`` into a record and file a row.

    The record directory is `{dest_dir or networks_path/user_id}/{network_id}`,
    keyed by a fresh id so two imports of identical bytes are two networks. The
    caller owns the source file either way: it is read, never moved.

    The row is flushed last, so a source that fails to convert leaves neither
    row nor directory; a failed flush takes the directory back down with it.
    """
    user = db.get(User, user_id)
    if not user or not has_permission(user, Permission.NETWORKS_MODIFY):
        msg = "User does not have permission to import networks"
        raise NetworkPermissionError(msg)

    n = load_source_network(file_path)
    network_id = uuid.uuid4()
    target_dir = dest_dir or settings.networks_path / str(user_id)
    dest = _write_record(n, target_dir, network_id)

    try:
        network = Network(
            id=network_id,
            user_id=user_id,
            source_run_id=source_run_id,
            project_id=project_id,
            visibility=visibility,
            filename=original_filename,
            record_path=str(dest),
            record_size=record_size(dest),
            source_path=source_path,
        )
        _apply_network_info(network, extract_network_info(n))
        db.add(network)
        db.flush()
    except Exception:
        # No row will reference the record, so it would only be an orphan.
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return network


def _write_record(n: pypsa.Network, target_dir: Path, network_id: uuid.UUID) -> Path:
    """Write ``n`` as the record directory `target_dir/network_id`."""
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / str(network_id)
    write_network_record(n, dest)
    return dest


class NetworkRegistrationError(Exception):
    """A file was refused. Carries the status the API should answer with.

    Not an HTTPException, since this also runs from the CLI where that would
    surface as an opaque unexpected error.
    """

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def register_network_path(db: Session, path: Path, user: User) -> Network:
    """Adopt the network file at ``path`` as a network owned by ``user``.

    The file is read, never moved or written to: what the app keeps is the
    record it converts the file into, so deleting the network leaves the user's
    own file alone. Registering the same path again re-reads it onto the
    existing row instead of forking a second one.
    """
    _validate_registration_path(path)

    existing = db.scalars(
        select(Network).where(
            Network.user_id == user.id,
            Network.source_path == str(path),
            Network.project_id.is_(None),
        )
    ).first()

    try:
        return _register_or_refresh(db, path, user, existing)
    except NetworkPermissionError:
        raise
    except (OSError, RecordError) as exc:
        # The user picks the file, so a read failure is a refusal, not a crash.
        msg = f"{path.name} is not a readable network file"
        raise NetworkRegistrationError(422, msg) from exc


def _register_or_refresh(
    db: Session, path: Path, user: User, existing: Network | None
) -> Network:
    """File a new row for ``path`` or re-read it onto the row it already has.

    Owns the cleanup of what it writes: whatever raises once the new record is
    on disk takes that directory with it, so the row either keeps the record it
    already had or never came into being. Only a committed row keeps a record,
    and only a committed refresh drops the one it superseded.
    """
    written: Path | None = None
    try:
        if existing is not None:
            superseded = Path(existing.record_path)
            written = _refresh_registered_network(existing, path)
            db.commit()
            shutil.rmtree(superseded, ignore_errors=True)
            db.refresh(existing)
            return existing

        network = import_network_file(
            path,
            original_filename=path.name,
            user_id=user.id,
            db=db,
            source_path=str(path),
        )
        written = Path(network.record_path)
        db.commit()
    except Exception:
        db.rollback()
        if written is not None:
            shutil.rmtree(written, ignore_errors=True)
        raise
    db.refresh(network)
    return network


def _refresh_registered_network(network: Network, path: Path) -> Path:
    """Re-read ``path`` onto an existing row, into a new record directory.

    A fresh directory rather than an overwrite, so a conversion that fails
    halfway leaves the row pointing at the record it already had. Returns the
    directory it wrote, which is the caller's to drop if the commit that
    follows fails; a failure before that return drops it here.
    """
    n = load_source_network(path)
    dest = _write_record(n, Path(network.record_path).parent, uuid.uuid4())
    try:
        info = extract_network_info(n)
        size = record_size(dest)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    network.filename = path.name
    network.record_path = str(dest)
    network.record_size = size
    _apply_network_info(network, info)
    return dest


def _validate_registration_path(path: Path) -> None:
    """Refuse anything but an existing network file at an absolute path."""
    if not path.is_absolute():
        raise NetworkRegistrationError(422, "path must be absolute")
    if path.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"only {_ACCEPTED_SUFFIXES} files can be registered"
        raise NetworkRegistrationError(422, msg)
    if not path.is_file():
        raise NetworkRegistrationError(404, f"File not found: {path}")


def load_network_service(
    record_paths: list[str] | list[Path], *, use_cache: bool = True
) -> NetworkService | NetworkCollectionService:
    """One path gets a NetworkService, several get a NetworkCollectionService."""
    if len(record_paths) == 1:
        return NetworkService(record_paths[0], use_cache=use_cache)
    return NetworkCollectionService(record_paths, use_cache=use_cache)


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
    ) or resolved.is_relative_to(settings.projects_path.resolve())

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
