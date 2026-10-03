"""Artifact service: report.md (the session's report row), specs.yaml,
bundle.yaml (both session-dir files).

Each artifact is read, written, and edited through the back-channel. Every
write runs the matching referee check, so the returned Verdict tells the
caller whether the file it just wrote passes -- the write itself persists
even on a failing verdict, so the agent can fix the file in a follow-up edit.
The one refusal is a specs.yaml write that rewrites the append-only `runs`.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.report import check_report, report_scaffold
from pypsa_app.backend.referee.specs import (
    check_specs,
    runs_rewrite,
    settled_entries,
    specs_scaffold,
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

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.referee.verdict import Stage, Verdict

ARTIFACT_NAMES: frozenset[str] = frozenset({"report.md", "specs.yaml", "bundle.yaml"})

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


def _report_text(db: Session, session: AgentSession) -> str:
    """report.md's current text: its report row's file, or the scaffold
    before the session's first write. Never creates a report."""
    report = session_report(db, session)
    if report is None:
        return report_scaffold()
    return read_report_file(session.project, report.id)


def read_artifact(db: Session, session: AgentSession, name: str) -> str:
    """Read an artifact, scaffolding specs.yaml on first read.

    report.md's scaffold is never written anywhere -- it exists only until
    the session's first write creates its report row. bundle.yaml has no
    scaffold, it does not exist until the agent's first bundle write, so a
    missing one is an error rather than a blank file.
    """
    _require_known(name)
    if name == "report.md":
        return _report_text(db, session)
    path = session_dir(session.project, session.id) / name
    if path.is_file():
        return path.read_text()
    if name == "bundle.yaml":
        msg = "bundle.yaml does not exist yet"
        raise ArtifactError(msg)
    scaffold = specs_scaffold()
    path.write_text(scaffold)
    return scaffold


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


def _check(db: Session, session: AgentSession, name: str, text: str) -> Verdict:
    if name == "report.md":
        return check_report(
            text,
            _STAGE,
            knowledge_root=settings.knowledge_path,
            entity_resolver=partial(unresolved_entity_refs, db, session.project_id),
        )
    sdir = session_dir(session.project, session.id)
    if name == "specs.yaml":
        return check_specs(sdir, _STAGE)
    bundle, verdict = check_bundle(text)
    if bundle is not None:
        verdict.merge(
            check_config_static(
                bundle,
                project_dir(session.project),
                settings.knowledge_path,
                specs=settled_entries(read_artifact(db, session, "specs.yaml")),
                workflow_sha=session.project.workflow_sha,
            )
        )
    return verdict


def write_artifact(
    db: Session, session: AgentSession, name: str, content: str
) -> Verdict:
    """Write an artifact and return its verdict. Persists even on a failing verdict.

    A specs.yaml write that rewrites `runs` raises ArtifactError before
    anything persists, since a persisted rewrite would erase the history.
    report.md's first write creates the session's report row (lazily);
    later writes update it.
    """
    _require_known(name)
    if name == "report.md":
        report = ensure_session_report(db, session)
        save_report(
            db,
            report,
            expected=report.updated_at,
            name=None,
            markdown=content,
            conflict=lambda _current: ArtifactError(
                "report.md changed while writing, read it and retry"
            ),
        )
    else:
        if name == "specs.yaml":
            refusal = runs_rewrite(read_artifact(db, session, name), content)
            if refusal is not None:
                raise ArtifactError(refusal)
        (session_dir(session.project, session.id) / name).write_text(content)
    return _check(db, session, name, content)


def edit_artifact(
    db: Session,
    session: AgentSession,
    name: str,
    old_string: str,
    new_string: str,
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
    return write_artifact(db, session, name, new_content)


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
            entity_resolver=partial(unresolved_entity_refs, db, session.project_id),
        ),
        "specs.yaml": check_specs(sdir, stage),
    }
