"""Staging a network upload for the `reconcile` job."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import httpx

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole, SourceOrigin, VerdictKind
from pypsa_app.backend.schemas.network import NetworkEntry
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.networks.scan import enqueue_reconcile
from pypsa_app.backend.services.networks.verdicts import set_verdict
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.utils.uploads import (
    max_upload_bytes,
    stream_to_file_with_limit,
)
from pypsa_app.backend.utils.validation import validate_external_url
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access


def check_source_suffix(filename: str) -> str:
    """The ingest suffix of `filename`, lowercased, or an `UnprocessableError`."""
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"Only {ACCEPTED_SOURCE_SUFFIXES} files are accepted"
        raise UnprocessableError(msg)
    return suffix


def check_source_url(scheme: str, path: str | None) -> str:
    """Refuse a non-http(s) scheme or an unknown suffix, return the URL's file name."""
    if scheme not in {"http", "https"}:
        msg = "URL must use http or https"
        raise UnprocessableError(msg)
    name = PurePosixPath(path or "").name
    check_source_suffix(name)
    return workdir_uploads.check_ingest_name(name)


def _converting(name: str) -> NetworkEntry:
    return NetworkEntry(
        path=workdir_networks.upload_listing_rel(name),
        state="converting",
        name=PurePosixPath(name).stem,
        origin="upload",
    )


def _forget_failed_upload(db: Session, project: Project, name: str) -> None:
    """Clear the final failure an earlier upload of `name` left."""
    set_verdict(
        db,
        project,
        workdir_networks.upload_listing_rel(name),
        None,
        only_if=lambda stored: (
            stored is not None
            and stored.kind is VerdictKind.FAILED
            and stored.origin is SourceOrigin.UPLOAD
            and not stored.transient
        ),
    )


def stage_upload_file(
    db: Session,
    access: Access,
    filename: str,
    chunks: Iterable[bytes],
) -> NetworkEntry:
    """Stage an uploaded file, refusing a live run first."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    name = PurePosixPath(filename).name
    check_source_suffix(name)
    workdir_uploads.check_ingest_name(name)
    require_workdir_writable(db, project)
    _forget_failed_upload(db, project, name)
    upload_id, path = workdir_uploads.stage_upload(project, name)
    try:
        stream_to_file_with_limit(
            chunks, workdir_uploads.partial_upload_path(path), max_upload_bytes()
        )
        workdir_uploads.finish_staged_upload(path)
        enqueue_reconcile(db, project.id)
        db.commit()
    except Exception:
        workdir_uploads.drop_staged_upload(project, upload_id)
        raise
    return _converting(name)


def stage_upload_url(db: Session, access: Access, url: str) -> NetworkEntry:
    """Open a staging for the file `url` names."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    try:
        validate_external_url(url)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc
    parsed = httpx.URL(url)
    name = check_source_url(parsed.scheme, parsed.path)
    require_workdir_writable(db, project)
    _forget_failed_upload(db, project, name)
    upload_id, _path = workdir_uploads.stage_upload(project, name, url=url)
    try:
        enqueue_reconcile(db, project.id)
        db.commit()
    except Exception:
        workdir_uploads.drop_staged_upload(project, upload_id)
        raise
    return _converting(name)
