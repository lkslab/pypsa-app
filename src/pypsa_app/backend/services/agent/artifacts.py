"""Artifact service: report.md, tracker.yaml, bundle.yaml under a session dir.

Each artifact is a plain file the agent reads, writes, and edits through the
back-channel. Every write runs the matching referee check, so the returned
Verdict tells the caller whether the file it just wrote passes -- the write
itself always persists, even on a failing verdict, so the agent can fix the
file in a follow-up edit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.report import check_report, report_scaffold
from pypsa_app.backend.referee.tracker import check_tracker, tracker_scaffold
from pypsa_app.backend.services.project_workdir import project_dir, session_dir
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.referee.verdict import Stage, Verdict

ARTIFACT_NAMES: frozenset[str] = frozenset({"report.md", "tracker.yaml", "bundle.yaml"})

# The referee stage these back-channel checks run at. Later phases add
# pre-bundle/post-oracle callers -- this service only ever writes during scoping.
_STAGE: Stage = "scoping"


class ArtifactError(DomainError):
    """Client-facing: names the artifact, never a filesystem path."""

    status_code = 422


class ArtifactNotFoundError(DomainError):
    """An observer peeked an unknown artifact name or one never written."""

    status_code = 404


def _require_known(name: str) -> None:
    if name not in ARTIFACT_NAMES:
        msg = f"unknown artifact: {name}"
        raise ArtifactError(msg)


def read_artifact(project: Project, session_id: uuid.UUID, name: str) -> str:
    """Read an artifact, scaffolding report.md/tracker.yaml on first read.

    bundle.yaml has no scaffold -- it does not exist until the agent's first
    bundle write, so a missing one is an error rather than a blank file.
    """
    _require_known(name)
    path = session_dir(project, session_id) / name
    if path.is_file():
        return path.read_text()
    if name == "bundle.yaml":
        msg = "bundle.yaml does not exist yet"
        raise ArtifactError(msg)
    scaffold = report_scaffold() if name == "report.md" else tracker_scaffold()
    (session_dir(project, session_id) / name).write_text(scaffold)
    return scaffold


def peek_artifact(project: Project, session_id: uuid.UUID, name: str) -> str:
    """Read an artifact without scaffolding.

    For an observer, not the model. Unlike `read_artifact`, a fresh
    session's report.md/tracker.yaml stay unwritten, so a read leaves no
    trace. Raises ArtifactNotFoundError for a name outside ARTIFACT_NAMES or
    one that has never been written.
    """
    if name not in ARTIFACT_NAMES:
        msg = "Unknown artifact"
        raise ArtifactNotFoundError(msg)
    path = session_dir(project, session_id) / name
    if not path.is_file():
        msg = f"{name} does not exist yet"
        raise ArtifactNotFoundError(msg)
    return path.read_text()


def _check(project: Project, session_id: uuid.UUID, name: str, text: str) -> Verdict:
    sdir = session_dir(project, session_id)
    if name == "report.md":
        return check_report(sdir, _STAGE, knowledge_root=settings.knowledge_path)
    if name == "tracker.yaml":
        return check_tracker(sdir, _STAGE)
    bundle, verdict = check_bundle(text)
    if bundle is not None:
        verdict.merge(
            check_config_static(bundle, project_dir(project), settings.knowledge_path)
        )
    return verdict


def write_artifact(
    project: Project, session_id: uuid.UUID, name: str, content: str
) -> Verdict:
    """Write an artifact and return its verdict. Persists even on a failing verdict."""
    _require_known(name)
    (session_dir(project, session_id) / name).write_text(content)
    return _check(project, session_id, name, content)


def edit_artifact(
    project: Project,
    session_id: uuid.UUID,
    name: str,
    old_string: str,
    new_string: str,
) -> Verdict:
    """Read, replace the single occurrence of old_string, then write.

    Not-found and non-unique old_string both raise ArtifactError, before
    anything is written.
    """
    _require_known(name)
    content = read_artifact(project, session_id, name)
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {name}"
        raise ArtifactError(msg)
    if count > 1:
        msg = f"old_string is not unique in {name} ({count} matches), add more context"
        raise ArtifactError(msg)
    new_content = content.replace(old_string, new_string)
    return write_artifact(project, session_id, name, new_content)


def latest_bundle_run_id(db: Session, session_id: uuid.UUID) -> str | None:
    """The session's newest completed bundle run id, or None without one.

    Surfaced as ``run_prefix`` in the artifact-check response so the client
    knows which run backs a post-oracle check.
    """
    run = db.scalars(
        select(Run)
        .where(
            Run.agent_session_id == session_id,
            Run.kind == "bundle",
            Run.status == RunStatus.COMPLETED,
        )
        .order_by(Run.created_at.desc())
        .limit(1)
    ).first()
    return str(run.id) if run is not None else None


def check_artifacts(
    project: Project, session_id: uuid.UUID, stage: Stage
) -> dict[str, Verdict]:
    """Run the report and tracker checks at stage. Read-only, scaffolds on first read.

    Reads both artifacts through `read_artifact` first, so a fresh session
    scaffolds them exactly like the artifact routes do, then checks each
    against the same session dir.
    """
    read_artifact(project, session_id, "report.md")
    read_artifact(project, session_id, "tracker.yaml")
    sdir = session_dir(project, session_id)
    return {
        "report.md": check_report(sdir, stage, knowledge_root=settings.knowledge_path),
        "tracker.yaml": check_tracker(sdir, stage),
    }
