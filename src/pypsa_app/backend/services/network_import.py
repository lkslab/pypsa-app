"""Converting a source file into a record and filing the row for it.

Covers the upload/registration edge: streaming a file in under a size limit,
gating its extension, converting it into a record directory, and registering
or refreshing the row that points at it. Registration builds on import, never
the other way around.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import Network, Permission, User, Visibility
from pypsa_app.backend.permissions import has_permission
from pypsa_app.backend.services.network_info import NetworkDbInfo, extract_network_info
from pypsa_app.backend.services.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
    RecordError,
    load_source_network,
    record_size,
    write_network_record,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Iterable

    import pypsa
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def check_source_suffix(filename: str) -> str:
    """The ingest suffix of ``filename``, lowercased, or a `ValueError`.

    pypsa picks its reader off the file name, so the suffix has to survive the
    trip through a temp path, and it matches it case-sensitively, hence the
    lowercasing here rather than at the comparison.
    """
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"Only {ACCEPTED_SOURCE_SUFFIXES} files are accepted"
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
    caller owns the source file either way, it is read, never moved.

    The row is flushed last, so a source that fails to convert leaves neither
    row nor directory. A failed flush takes the directory back down with it.
    """
    user = db.get(User, user_id)
    if not user or not has_permission(user, Permission.NETWORKS_MODIFY):
        msg = "User does not have permission to import networks"
        raise NetworkPermissionError(msg)

    n = load_source_network(file_path, display_name=original_filename)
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

    The file is read, never moved or written to. What the app keeps is the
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

    Owns the cleanup of what it writes. Whatever raises once the new record is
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
    follows fails. A failure before that return drops it here.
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
        msg = f"only {ACCEPTED_SOURCE_SUFFIXES} files can be registered"
        raise NetworkRegistrationError(422, msg)
    if not path.is_file():
        raise NetworkRegistrationError(404, f"File not found: {path}")
