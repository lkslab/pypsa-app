"""Artifact service: specs.yaml and bundle.yaml (session-dir files).

Every write runs the matching referee check and returns its Verdict. The write
persists even on a failing verdict, so the agent can fix the file in a follow-up edit.
The one refusal is a specs.yaml write that rewrites the append-only `runs`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole, RunStatus
from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.specs import (
    check_specs,
    runs_rewrite,
    settled_entries,
    specs_scaffold,
)
from pypsa_app.backend.schemas.agent import AgentArtifactCheckResponse
from pypsa_app.backend.schemas.artifacts import ArtifactContent
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.agent.stage import (
    latest_bundle_run_id,
    session_stage,
)
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import (
    project_dir,
    session_dir,
    session_file_path,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.referee.verdict import Verdict
    from pypsa_app.backend.services.access.policy import Access

ARTIFACT_NAMES: frozenset[str] = frozenset({"specs.yaml", "bundle.yaml"})


def _require_known(name: str) -> None:
    if name not in ARTIFACT_NAMES:
        msg = f"unknown artifact: {name}"
        raise UnprocessableError(msg)


def read_artifact(session: AgentSession, name: str) -> str:
    """Read an artifact, scaffolding specs.yaml on first read.

    bundle.yaml has no scaffold, it does not exist until the agent's first
    bundle write, so a missing one is an error rather than a blank file.
    """
    _require_known(name)
    path = session_file_path(session.project, session.id, name)
    if path.is_file():
        return path.read_text()
    if name == "bundle.yaml":
        msg = "bundle.yaml does not exist yet"
        raise UnprocessableError(msg)
    scaffold = specs_scaffold(effective_profile(session.project))
    path.write_text(scaffold)
    return scaffold


def peek_artifact(session: AgentSession, name: str) -> ArtifactContent:
    """Read an artifact without scaffolding.

    For an observer, not the model. Unlike `read_artifact`, a fresh
    session's specs.yaml stays unwritten, so a read leaves no
    trace. Raises NotFoundError for a name outside ARTIFACT_NAMES or
    one that has never been written.
    """
    if name not in ARTIFACT_NAMES:
        msg = "Unknown artifact"
        raise NotFoundError(msg)
    path = session_file_path(session.project, session.id, name)
    if not path.is_file():
        msg = f"{name} does not exist yet"
        raise NotFoundError(msg)
    return ArtifactContent(name=name, content=path.read_text())


def _check_bundle(session: AgentSession, text: str) -> Verdict:
    bundle, verdict = check_bundle(text)
    if bundle is not None:
        verdict.merge(
            check_config_static(
                bundle,
                project_dir(session.project),
                settings.knowledge_path,
                specs=settled_entries(read_artifact(session, "specs.yaml")),
                workflow_sha=session.project.workflow_sha,
                profile=effective_profile(session.project),
            )
        )
    return verdict


def write_artifact(
    db: Session, access: Access, session: AgentSession, name: str, content: str
) -> Verdict:
    """Write an artifact and return its verdict. Persists even on a failing verdict.

    A specs.yaml write is checked at the stage derived before it persists.

    A specs.yaml write that rewrites `runs` raises UnprocessableError before
    anything persists, since a persisted rewrite would erase the history.
    """
    require(access, ProjectRole.EDITOR)
    _require_known(name)
    path = session_file_path(session.project, session.id, name)
    if name == "specs.yaml":
        stage = session_stage(db, session)
        refusal = runs_rewrite(read_artifact(session, name), content)
        if refusal is not None:
            raise UnprocessableError(refusal)
        path.write_text(content)
        return check_specs(
            session_dir(session.project, session.id),
            stage,
            effective_profile(session.project),
        )
    path.write_text(content)
    return _check_bundle(session, content)


def edit_artifact(
    db: Session,
    access: Access,
    session: AgentSession,
    name: str,
    old_string: str,
    new_string: str,
) -> Verdict:
    """Read, replace the single occurrence of old_string, then write.

    Not-found and non-unique old_string both raise UnprocessableError, before
    anything is written.
    """
    require(access, ProjectRole.EDITOR)
    _require_known(name)
    content = read_artifact(session, name)
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {name}"
        raise UnprocessableError(msg)
    if count > 1:
        msg = f"old_string is not unique in {name} ({count} matches), add more context"
        raise UnprocessableError(msg)
    new_content = content.replace(old_string, new_string)
    return write_artifact(db, access, session, name, new_content)


def check_artifacts(db: Session, session: AgentSession) -> AgentArtifactCheckResponse:
    """Run the specs check at the session's derived stage.

    Read-only apart from scaffolding specs.yaml on first read. `run_prefix` is
    the newest completed bundle run, looked up only post-oracle.
    """
    read_artifact(session, "specs.yaml")
    stage = session_stage(db, session)
    specs = check_specs(
        session_dir(session.project, session.id),
        stage,
        effective_profile(session.project),
    )
    run_prefix = (
        latest_bundle_run_id(db, session.id, (RunStatus.COMPLETED,))
        if stage == "post-oracle"
        else None
    )
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefix=run_prefix,
        specs=specs,
        passed=not specs.failed,
    )
