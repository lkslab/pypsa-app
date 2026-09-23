"""Artifact service: report.md (the session's report row), specs.yaml and
bundle.yaml (both session-dir files).

Each artifact is read, written, and edited through the back-channel. Every
write runs the matching referee check, so the returned Verdict tells the
caller whether the file it just wrote passes -- the write itself always
persists, even on a failing verdict, so the agent can fix the file in a
follow-up edit. A bundle write also stages the overlay the bundle needs
(`services/agent/overlay.py`), so a stale payload patch or a missing data
source surfaces here, at write time, not at submit.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.bundle_static import check_bundle_static
from pypsa_app.backend.referee.report import check_report, report_scaffold
from pypsa_app.backend.referee.specs import check_specs, specs_scaffold
from pypsa_app.backend.services.agent.overlay import (
    empty_overlay,
    needs_overlay,
    stage_overlay,
)
from pypsa_app.backend.services.agent.session_report import (
    ensure_session_report,
    session_report,
)
from pypsa_app.backend.services.projects.workdir import (
    project_dir,
    read_report_file,
    session_dir,
)
from pypsa_app.backend.services.refs import unresolved_entity_refs
from pypsa_app.backend.services.report import save_report
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project
    from pypsa_app.backend.referee.verdict import Stage, Verdict

SPECS = "specs.yaml"
ARTIFACT_NAMES: frozenset[str] = frozenset({"report.md", SPECS, "bundle.yaml"})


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


def ensure_specs(db: Session, session: AgentSession) -> None:
    """Scaffold the session's specs.yaml when it is not there yet.

    Called at session creation, so every session carries a specs file from
    its first turn: filled by the study interview, or the empty scaffold the
    main agent reads as context in a session that never ran one. Idempotent,
    the same first-read scaffolding `read_artifact` does.
    """
    read_artifact(db, session, SPECS)


def _report_text(db: Session, session: AgentSession) -> str:
    """report.md's current text: its report row's file, or the scaffold
    before the session's first write. Never creates a report."""
    report = session_report(db, session)
    if report is None:
        return report_scaffold()
    return read_report_file(session.project, report.id)


def read_session_artifact(project: Project, session_id: uuid.UUID, name: str) -> str:
    """Read a session-dir artifact (specs.yaml, bundle.yaml) by project and
    session id, scaffolding specs.yaml on first read.

    The bundle service and the landing state read these off the session dir
    with no session row in hand; report.md lives on the report row and is
    only reachable through `read_artifact`.
    """
    _require_known(name)
    if name == "report.md":
        msg = "report.md is read through the session, not the session dir"
        raise ArtifactError(msg)
    path = session_dir(project, session_id) / name
    if path.is_file():
        return path.read_text()
    if name == "bundle.yaml":
        msg = "bundle.yaml does not exist yet"
        raise ArtifactError(msg)
    scaffold = specs_scaffold()
    path.write_text(scaffold)
    return scaffold


def peek_session_artifact(
    project: Project, session_id: uuid.UUID, name: str
) -> str | None:
    """`read_session_artifact` without scaffolding: None when never written."""
    _require_known(name)
    path = session_dir(project, session_id) / name
    return path.read_text() if path.is_file() else None


def read_artifact(db: Session, session: AgentSession, name: str) -> str:
    """Read an artifact, scaffolding tracker.yaml on first read.

    report.md's scaffold is never written anywhere -- it exists only until
    the session's first write creates its report row. bundle.yaml has no
    scaffold, it does not exist until the agent's first bundle write, so a
    missing one is an error rather than a blank file.
    """
    _require_known(name)
    if name == "report.md":
        return _report_text(db, session)
    return read_session_artifact(session.project, session.id, name)


def peek_artifact(db: Session, session: AgentSession, name: str) -> str:
    """Read an artifact without scaffolding.

    For an observer, not the model. Unlike `read_artifact`, a fresh
    session's report/specs.yaml stay unwritten, so a read leaves no
    trace. Raises ArtifactNotFoundError for a name outside ARTIFACT_NAMES or
    one that has never been written.
    """
    if name not in ARTIFACT_NAMES:
        msg = "Unknown artifact"
        raise ArtifactNotFoundError(msg)
    if name == "report.md":
        report = session_report(db, session)
        if report is None:
            msg = f"{name} does not exist yet"
            raise ArtifactNotFoundError(msg)
        return read_report_file(session.project, report.id)
    path = session_dir(session.project, session.id) / name
    if not path.is_file():
        msg = f"{name} does not exist yet"
        raise ArtifactNotFoundError(msg)
    return path.read_text()


def _check(
    db: Session, session: AgentSession, name: str, text: str, stage: Stage
) -> Verdict:
    project = session.project
    sdir = session_dir(project, session.id)
    if name == "report.md":
        return check_report(
            text,
            stage,
            knowledge_root=settings.knowledge_path,
            session_dir=sdir,
            entity_resolver=partial(unresolved_entity_refs, db, session.project_id),
        )
    if name == "specs.yaml":
        return check_specs(sdir, stage)
    # The overlay (method payloads, code/rule/data changes) is staged
    # against the checkout first, so the config surface the static check
    # reads includes what the submission would stitch in. A config-only
    # bundle never touches git.
    parsed, parse_verdict = check_bundle(text)
    if parsed is None:
        return parse_verdict
    if needs_overlay(parsed):
        overlay, overlay_verdict = stage_overlay(
            project, session.id, parsed, settings.knowledge_path
        )
    else:
        overlay, overlay_verdict = empty_overlay(""), None
    _bundle, verdict = check_bundle_static(
        text,
        peek_session_artifact(project, session.id, SPECS) or "",
        project_dir(project),
        settings.knowledge_path,
        project.workflow_sha,
        overlay=overlay.texts(),
    )
    if overlay_verdict is not None:
        verdict.merge(overlay_verdict)
    return verdict


def write_artifact(
    db: Session,
    session: AgentSession,
    name: str,
    content: str,
    stage: Stage = "scoping",
) -> Verdict:
    """Write an artifact and return its verdict at `stage`.

    Persists even on a failing verdict. The stage is the study's current
    one (see `services.agent.stage`), so a report written once every
    scoping key is settled is judged by the pre-bundle rules. report.md's
    first write creates the session's report row (lazily, and never for a
    subagent's own child session); later writes update it.
    """
    _require_known(name)
    if name == "report.md":
        report = ensure_session_report(db, session)
        save_report(db, report, name=None, markdown=content)
    else:
        (session_dir(session.project, session.id) / name).write_text(content)
    return _check(db, session, name, content, stage)


def edit_artifact(
    db: Session,
    session: AgentSession,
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
    content = read_artifact(db, session, name)
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {name}"
        raise ArtifactError(msg)
    if count > 1:
        msg = f"old_string is not unique in {name} ({count} matches), add more context"
        raise ArtifactError(msg)
    new_content = content.replace(old_string, new_string)
    return write_artifact(db, session, name, new_content, stage)


def check_artifacts(
    db: Session, session: AgentSession, stage: Stage
) -> dict[str, Verdict]:
    """Run the report and specs checks at stage. Read-only, scaffolds
    specs.yaml on first read. report.md's scaffold is never written."""
    report_text = read_artifact(db, session, "report.md")
    read_artifact(db, session, "specs.yaml")
    sdir = session_dir(session.project, session.id)
    return {
        "report.md": check_report(
            report_text,
            stage,
            knowledge_root=settings.knowledge_path,
            session_dir=sdir,
            entity_resolver=partial(unresolved_entity_refs, db, session.project_id),
        ),
        "specs.yaml": check_specs(sdir, stage),
    }
