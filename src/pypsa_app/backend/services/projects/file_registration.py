"""Registering a network file that already lives on the user's own disk.

The local-mode counterpart to uploading: the file is read where it is, never
moved or written to, and what the app keeps is the record it converts the file
into. Registering the same path again re-reads it onto the existing row
instead of forking a second one; a name given then replaces the row's, an
absent one leaves it. Builds on `networks.importer`, never the other way
around.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import RegistrationError
from pypsa_app.backend.kernel.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
    RecordError,
    load_source_network,
    record_size,
)
from pypsa_app.backend.kernel.workdir import delete_project_dir
from pypsa_app.backend.models import Network, ProjectMember, ProjectRole
from pypsa_app.backend.services.networks.importer import (
    apply_network_info,
    import_network_file,
    rename_note,
    write_record,
)
from pypsa_app.backend.services.networks.info import extract_network_info
from pypsa_app.backend.services.projects.project import create_project

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

logger = logging.getLogger(__name__)


def register_single_file(db: Session, path: Path, user: User) -> Network:
    """Adopt the network file at ``path``, in a project named after its stem.

    Mirrors a registered directory reattaching to the same project: registering
    the same path again finds the network it already filed (in a project
    ``user`` owns) and refreshes that row instead of creating a second project.
    Otherwise files a new stem-named project and registers into it, deleting
    that project again if registering into it fails, since a launch that
    never succeeds must not leave an orphan project behind. A project reused
    from an existing match is never deleted, whatever registering into it does.
    """
    _validate_registration_path(path)

    existing = db.scalars(
        select(Network)
        .join(ProjectMember, ProjectMember.project_id == Network.project_id)
        .where(
            Network.source_path == str(path),
            ProjectMember.user_id == user.id,
            ProjectMember.role == ProjectRole.OWNER,
        )
        .order_by(Network.created_at, Network.id)
    ).first()

    if existing is not None:
        return register_network_path(db, path, user, existing.project)

    project = create_project(db, owner=user, name=path.stem, description=None)
    try:
        return register_network_path(db, path, user, project)
    except Exception:
        # Captured before the cleanup try: a failed cleanup commit leaves the
        # session pending-rollback, which would raise reading project.id back
        # off the (now expired) instance inside the except below.
        project_id = project.id
        # The row goes first: if the cleanup commit itself raises, the
        # original registration failure must still win, and a project row
        # must never survive pointing at a directory already removed.
        try:
            db.delete(project)
            db.commit()
            delete_project_dir(project)
        except Exception:
            logger.warning(
                "Failed to clean up project %s after failed registration",
                project_id,
                exc_info=True,
            )
        raise


def register_network_path(
    db: Session, path: Path, user: User, project: Project, *, name: str | None = None
) -> Network:
    """Adopt the network file at ``path`` as a network in ``project``.

    The file is read, never moved or written to. What the app keeps is the
    record it converts the file into, so deleting the network leaves the user's
    own file alone. Registering the same path again, into the same project,
    re-reads it onto the existing row instead of forking a second one. ``name``
    is the row's display name when given (on a re-registration it replaces the
    row's); absent, a new row is named after the file (its own name, else the
    filename's stem) and an existing row keeps the name it has.
    """
    _validate_registration_path(path)

    existing = db.scalars(
        select(Network).where(
            Network.source_path == str(path),
            Network.project_id == project.id,
        )
    ).first()

    try:
        return _register_or_refresh(db, path, user, project, existing, name=name)
    except OSError as exc:
        # The user picks the file, so a read failure is a refusal, not a crash.
        msg = f"{path.name} is not a readable network file"
        raise RegistrationError(422, msg) from exc
    except RecordError as exc:
        # The record layer already says what is wrong with the file, and that
        # reason is the only thing the user can act on.
        raise RegistrationError(422, f"{path.name}: {exc.detail}") from exc


def _register_or_refresh(
    db: Session,
    path: Path,
    user: User,
    project: Project,
    existing: Network | None,
    *,
    name: str | None,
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
            written = _refresh_registered_network(existing, path, name=name)
            db.commit()
            shutil.rmtree(superseded, ignore_errors=True)
            db.refresh(existing)
            return existing

        network = import_network_file(
            path,
            original_filename=path.name,
            path_key=user.id,
            db=db,
            source_path=str(path),
            project_id=project.id,
            name=name,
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


def _refresh_registered_network(
    network: Network, path: Path, *, name: str | None
) -> Path:
    """Re-read ``path`` onto an existing row, into a new record directory.

    A fresh directory rather than an overwrite, so a conversion that fails
    halfway leaves the row pointing at the record it already had. Returns the
    directory it wrote, which is the caller's to drop if the commit that
    follows fails. A failure before that return drops it here. ``name``
    replaces the row's name; absent, the row keeps the one it has (a rename
    survives a refresh), falling back to the file only if it never had one.
    """
    n, renames = load_source_network(path)
    dest = write_record(n, Path(network.record_path).parent, uuid.uuid4())
    try:
        info = extract_network_info(n)
        size = record_size(dest)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    network.filename = path.name
    network.record_path = str(dest)
    network.record_size = size
    network.rename_note = rename_note(renames)
    apply_network_info(network, info, name=name or network.name)
    return dest


def _validate_registration_path(path: Path) -> None:
    """Refuse anything but an existing network file at an absolute path."""
    if not path.is_absolute():
        raise RegistrationError(422, "path must be absolute")
    if path.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"only {ACCEPTED_SOURCE_SUFFIXES} files can be registered"
        raise RegistrationError(422, msg)
    if not path.is_file():
        raise RegistrationError(404, f"File not found: {path}")
