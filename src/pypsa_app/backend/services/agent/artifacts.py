"""Artifact service: report.md, tracker.yaml, bundle.yaml under a session dir.

Each artifact is a plain file the agent reads, writes, and edits through the
back-channel. Every write runs the matching referee check, so the returned
Verdict tells the caller whether the file it just wrote passes -- the write
itself always persists, even on a failing verdict, so the agent can fix the
file in a follow-up edit. A bundle write also stages the overlay the bundle
needs (`services/agent/overlay.py`), so a stale payload patch or a missing
data source surfaces here, at write time, not at submit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.bundle_static import check_bundle_static
from pypsa_app.backend.referee.report import check_report, report_scaffold
from pypsa_app.backend.referee.tracker import check_tracker, tracker_scaffold
from pypsa_app.backend.services.agent.overlay import (
    empty_overlay,
    needs_overlay,
    stage_overlay,
)
from pypsa_app.backend.services.project_workdir import project_dir, session_dir
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.referee.verdict import Stage, Verdict

ARTIFACT_NAMES: frozenset[str] = frozenset({"report.md", "tracker.yaml", "bundle.yaml"})


class ArtifactError(DomainError):
    """Client-facing: names the artifact, never a filesystem path."""

    status_code = 422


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


def peek_artifact(project: Project, session_id: uuid.UUID, name: str) -> str | None:
    """Read an artifact without scaffolding. None when the file does not exist.

    For an observer, not the model. Unlike `read_artifact`, a fresh
    session's report.md/tracker.yaml stay unwritten, so a read leaves no
    trace.
    """
    _require_known(name)
    path = session_dir(project, session_id) / name
    return path.read_text() if path.is_file() else None


def _check(
    project: Project, session_id: uuid.UUID, name: str, text: str, stage: Stage
) -> Verdict:
    sdir = session_dir(project, session_id)
    if name == "report.md":
        return check_report(sdir, stage, knowledge_root=settings.knowledge_path)
    if name == "tracker.yaml":
        return check_tracker(sdir, stage)
    # The overlay (method payloads, code/rule/data changes) is staged
    # against the checkout first, so the config surface the static check
    # reads includes what the submission would stitch in. A config-only
    # bundle never touches git.
    parsed, parse_verdict = check_bundle(text)
    if parsed is None:
        return parse_verdict
    if needs_overlay(parsed):
        overlay, overlay_verdict = stage_overlay(
            project, session_id, parsed, settings.knowledge_path
        )
    else:
        overlay, overlay_verdict = empty_overlay(""), None
    _bundle, verdict = check_bundle_static(
        text,
        peek_artifact(project, session_id, "tracker.yaml"),
        project_dir(project),
        settings.knowledge_path,
        project.workflow_sha,
        overlay=overlay.texts(),
    )
    if overlay_verdict is not None:
        verdict.merge(overlay_verdict)
    return verdict


def write_artifact(
    project: Project,
    session_id: uuid.UUID,
    name: str,
    content: str,
    stage: Stage = "scoping",
) -> Verdict:
    """Write an artifact and return its verdict at `stage`.

    Persists even on a failing verdict. The stage is the study's current
    one (see `services.agent.stage`), so a report written once every
    scoping key is settled is judged by the pre-bundle rules.
    """
    _require_known(name)
    (session_dir(project, session_id) / name).write_text(content)
    return _check(project, session_id, name, content, stage)


def edit_artifact(
    project: Project,
    session_id: uuid.UUID,
    name: str,
    old_string: str,
    new_string: str,
    stage: Stage = "scoping",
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
    return write_artifact(project, session_id, name, new_content, stage)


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
