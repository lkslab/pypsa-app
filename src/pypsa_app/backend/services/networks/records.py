"""One network record: its detail, its path lookup and its deletion."""

from __future__ import annotations

import contextlib
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError, DomainError, NotFoundError
from pypsa_app.backend.models import ProjectRole, SourceOrigin, VerdictKind
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import NetworkDetail
from pypsa_app.backend.services.access.policy import require, resolved_role
from pypsa_app.backend.services.networks.info import record_info
from pypsa_app.backend.services.networks.scan import (
    display_name,
    ready_entry,
    scan,
)
from pypsa_app.backend.services.networks.verdicts import read_verdicts, set_verdict
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import tree as workdir_tree
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.networks import ScannedRecord
from pypsa_app.backend.workdir.record import read_stamp, record_version

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access


def require_network(project: Project, path: str) -> Path:
    """The record directory at `path`, or `NotFoundError`."""
    return workdir_networks.network_record_dir(project, path)


def optional_network(project: Project, path: str) -> Path | None:
    """`require_network`, with `None` for a path that is no record."""
    try:
        return require_network(project, path)
    except NotFoundError:
        return None


def network_name(record_dir: Path, path: str) -> str:
    """The display name of the record at `path`, the one the listing shows."""
    return display_name(read_stamp(record_dir), path)


def network_detail(db: Session, access: Access, path: str) -> NetworkDetail:
    """The network at `path` with the headline facts its record carries."""
    project = access.project
    record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    entry = ready_entry(ScannedRecord(path, stamp, record_version(record_dir)))
    listed = next(
        (item for item in scan(db, project, live=False).entries if item.path == path),
        None,
    )
    if listed is not None and listed.state != "ready":
        entry = entry.model_copy(update={"state": listed.state, "error": listed.error})
    info = record_info(record_dir)
    meta = info["meta"]
    tags = meta.get("tags") if meta else None
    return NetworkDetail(
        **entry.model_dump(),
        rename_note=stamp.rename_note if stamp else None,
        dimensions=info["dimensions"],
        components_count=info["components_count"],
        meta=meta,
        facets=info["facets"],
        tags=tags if isinstance(tags, list) else None,
        effective_role=resolved_role(access),
    )


def _clear_upload_failure(db: Session, project: Project, path: str) -> bool:
    """Clear the failed-upload verdict at `path` when no source file is there."""
    verdict = read_verdicts(db, project).get(path)
    if (
        verdict is None
        or verdict.kind is not VerdictKind.FAILED
        or verdict.origin is not SourceOrigin.UPLOAD
    ):
        return False
    try:
        workdir_tree.resolve_workdir_file(project, path, fetch=False)
    except DomainError:
        pass
    else:
        return False
    set_verdict(db, project, path, None)
    return True


def delete_network(access: Access, path: str) -> MessageResponse:
    """Remove the uploaded network at `path`, or a failed upload's verdict."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    record_dir = optional_network(project, path)
    if record_dir is None:
        with new_session() as db:
            cleared = _clear_upload_failure(db, project, path)
        if cleared:
            name = PurePosixPath(path).stem
            return MessageResponse(message=f"Network {name} deleted successfully")
        record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    if stamp is None or stamp.origin != "upload":
        msg = (
            "Only an uploaded network can be deleted; this one is regenerated "
            "from its source file or by a workflow"
        )
        raise ConflictError(msg)
    # Source first, or a record deleted ahead of it would resurrect as a converted one.
    if stamp.source_path and workdir_networks.record_rel_for(stamp.source_path) == path:
        workdir_uploads.remove_source(project, stamp.source_path)
    # A sweep may have deleted it already.
    with contextlib.suppress(NotFoundError):
        workdir_networks.delete_network_record(project, path)
    with new_session() as db:
        request_publish(db, project.id, cause="write")
        db.commit()
    name = PurePosixPath(path).stem
    return MessageResponse(message=f"Network {name} deleted successfully")
