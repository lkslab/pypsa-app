"""Converting a source file into a record and filing the row for it.

Gates the source suffix, converts the file into a record directory, and files
the row that points at it. The record directory exists only if the row
committed; either failing takes the other down with it.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError, UnsupportedSourceError
from pypsa_app.backend.kernel.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
    load_source_network,
    record_size,
    write_network_record,
)
from pypsa_app.backend.models import Network
from pypsa_app.backend.services.networks.info import NetworkDbInfo, extract_network_info
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pypsa
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def check_source_suffix(filename: str) -> str:
    """The ingest suffix of ``filename``, lowercased, or an `UnsupportedSourceError`.

    pypsa picks its reader off the file name, so the suffix has to survive the
    trip through a temp path, and it matches it case-sensitively, hence the
    lowercasing here rather than at the comparison.
    """
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"Only {ACCEPTED_SOURCE_SUFFIXES} files are accepted"
        raise UnsupportedSourceError(msg)
    return suffix


def check_source_url(scheme: str, path: str | None) -> None:
    """Refuse a non-http(s) scheme, then a path whose suffix is no source format."""
    if scheme not in {"http", "https"}:
        msg = "URL must use http or https"
        raise DomainError(msg)
    check_source_suffix(PurePosixPath(path or "").name)


def rename_note(renames: Mapping[str, Mapping[str, str]]) -> str | None:
    """The client-facing note on names pypsa suffixed on load, `None` when clean.

    Counts per component type, in the order the loader reported them.
    """
    counts = [(component, len(names)) for component, names in renames.items() if names]
    total = sum(count for _, count in counts)
    if not total:
        return None
    breakdown = ", ".join(f"{component} {count}" for component, count in counts)
    if total == 1:
        return f"1 clashing name was suffixed with its component type: {breakdown}."
    return (
        f"{total} clashing names were suffixed with their component type: {breakdown}."
    )


def apply_network_info(network: Network, info: NetworkDbInfo) -> None:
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


def import_network_file(  # noqa: PLR0913
    file_path: Path,
    original_filename: str,
    path_key: uuid.UUID,
    db: Session,
    source_run_id: uuid.UUID | None = None,
    *,
    source_path: str | None = None,
    project_id: uuid.UUID,
    dest_dir: Path | None = None,
) -> Network:
    """Convert the source file at ``file_path`` into a record and file a row.

    The record directory is `{dest_dir or networks_path/path_key}/{network_id}`,
    keyed by a fresh id so two imports of identical bytes are two networks. The
    caller owns the source file either way, it is read, never moved. ``path_key``
    is a directory-namespacing value only (the caller's id when there is no
    ``dest_dir``), never persisted on the row.

    The row is flushed last, so a source that fails to convert leaves neither
    row nor directory. A failed flush takes the directory back down with it.
    The caller has already authorized the request and resolved the project,
    this function only converts.
    """
    n, renames = load_source_network(file_path, display_name=original_filename)
    network_id = uuid.uuid4()
    target_dir = dest_dir or settings.networks_path / str(path_key)
    dest = write_record(n, target_dir, network_id)

    try:
        network = Network(
            id=network_id,
            source_run_id=source_run_id,
            project_id=project_id,
            filename=original_filename,
            record_path=str(dest),
            record_size=record_size(dest),
            source_path=source_path,
            rename_note=rename_note(renames),
        )
        apply_network_info(network, extract_network_info(n))
        db.add(network)
        db.flush()
    except Exception:
        # No row will reference the record, so it would only be an orphan.
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return network


def commit_imported_network(db: Session, network: Network) -> None:
    """Commit the row `import_network_file` flushed, or take its record down.

    The record directory exists for that row alone, so a failed commit would
    orphan it on disk.
    """
    record = Path(network.record_path)
    try:
        db.commit()
    except Exception:
        db.rollback()
        shutil.rmtree(record, ignore_errors=True)
        raise


def write_record(n: pypsa.Network, target_dir: Path, network_id: uuid.UUID) -> Path:
    """Write ``n`` as the record directory `target_dir/network_id`."""
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / str(network_id)
    write_network_record(n, dest)
    return dest
