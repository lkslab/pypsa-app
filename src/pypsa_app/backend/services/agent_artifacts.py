"""Artifact service: report.md, tracker.yaml, bundle.yaml under a session dir.

Each artifact is a plain file the agent reads, writes, and edits through the
back-channel. Every write runs the matching referee check, so the returned
Verdict tells the caller whether the file it just wrote passes -- the write
itself always persists, even on a failing verdict, so the agent can fix the
file in a follow-up edit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.report import check_report, report_scaffold
from pypsa_app.backend.referee.tracker import check_tracker, tracker_scaffold
from pypsa_app.backend.services.project_workdir import (
    ensure_session_dir,
    project_dir,
    session_dir,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.referee.verdict import Stage, Verdict

ARTIFACT_NAMES: frozenset[str] = frozenset({"report.md", "tracker.yaml", "bundle.yaml"})

# The referee stage these back-channel checks run at. Later phases add
# pre-bundle/post-oracle callers -- this service only ever writes during scoping.
_STAGE: Stage = "scoping"


class ArtifactError(Exception):
    """Client-facing: names the artifact, never a filesystem path."""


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
    sdir = ensure_session_dir(project, session_id)
    (sdir / name).write_text(scaffold)
    return scaffold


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
    sdir = ensure_session_dir(project, session_id)
    (sdir / name).write_text(content)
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
