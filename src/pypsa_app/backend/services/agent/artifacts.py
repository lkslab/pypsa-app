"""Artifact service: specs.yaml and bundle.yaml, both session-dir files.

Every write runs the matching referee check and returns its Verdict. The write
always persists, even on a failing verdict, so the agent can fix the file in a
follow-up edit. A bundle write also stages the files the bundle needs
(`services/agent/staging.py`), so a malformed payload, a core-file change or
a missing data source surfaces here, at write time, not at submit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    session_dir,
)
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.referee.bundle import check_bundle
from pypsa_app.backend.referee.bundle_static import check_bundle_static
from pypsa_app.backend.referee.specs import check_specs, runs_rewrite, specs_scaffold
from pypsa_app.backend.schemas.artifacts import ArtifactContent
from pypsa_app.backend.services.agent.staging import (
    empty_staging,
    needs_staging,
    stage_submission,
)
from pypsa_app.backend.services.projects.workflow import effective_profile
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import AgentSession, Project
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.referee.verdict import Stage, Verdict

SPECS = "specs.yaml"
ARTIFACT_NAMES: frozenset[str] = frozenset({SPECS, "bundle.yaml"})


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


def ensure_specs(session: AgentSession) -> None:
    """Scaffold the session's specs.yaml when it is not there yet.

    Called at session creation, so every session carries a specs file from
    its first turn: filled by the study interview, or the empty scaffold the
    main agent reads as context in a session that never ran one. Idempotent,
    the same first-read scaffolding `read_artifact` does.
    """
    read_artifact(session, SPECS)


def read_session_artifact(project: Project, session_id: uuid.UUID, name: str) -> str:
    """Read a session-dir artifact (specs.yaml, bundle.yaml) by project and
    session id, scaffolding specs.yaml on first read.

    The bundle service and the landing state read these off the session dir
    with no session row in hand.
    """
    _require_known(name)
    path = session_dir(project, session_id) / name
    if path.is_file():
        return path.read_text()
    if name == "bundle.yaml":
        msg = "bundle.yaml does not exist yet"
        raise ArtifactError(msg)
    scaffold = specs_scaffold(effective_profile(project))
    path.write_text(scaffold)
    return scaffold


def peek_session_artifact(
    project: Project, session_id: uuid.UUID, name: str
) -> str | None:
    """`read_session_artifact` without scaffolding: None when never written."""
    _require_known(name)
    path = session_dir(project, session_id) / name
    return path.read_text() if path.is_file() else None


def read_artifact(session: AgentSession, name: str) -> str:
    """Read an artifact, scaffolding specs.yaml on first read.

    bundle.yaml has no scaffold, it does not exist until the agent's first
    bundle write, so a missing one is an error rather than a blank file.
    """
    _require_known(name)
    return read_session_artifact(session.project, session.id, name)


def peek_artifact(session: AgentSession, name: str) -> ArtifactContent:
    """Read an artifact without scaffolding.

    For an observer, not the model. Unlike `read_artifact`, a fresh
    session's specs.yaml stays unwritten, so a read leaves no trace. Raises
    ArtifactNotFoundError for a name outside ARTIFACT_NAMES or one that has
    never been written.
    """
    if name not in ARTIFACT_NAMES:
        msg = "Unknown artifact"
        raise ArtifactNotFoundError(msg)
    path = session_dir(session.project, session.id) / name
    if not path.is_file():
        msg = f"{name} does not exist yet"
        raise ArtifactNotFoundError(msg)
    return ArtifactContent(name=name, content=path.read_text())


def _check(session: AgentSession, name: str, text: str, stage: Stage) -> Verdict:
    project = session.project
    sdir = session_dir(project, session.id)
    if name == "specs.yaml":
        return check_specs(sdir, stage, effective_profile(project))
    parsed, parse_verdict = check_bundle(text)
    if parsed is None:
        return parse_verdict
    # Staged first: the static check reads the payload layers and rule texts.
    if needs_staging(parsed):
        staging, staging_verdict = stage_submission(
            project, session.id, parsed, settings.knowledge_path
        )
    else:
        staging, staging_verdict = empty_staging(""), None
    _bundle, verdict = check_bundle_static(
        text,
        peek_session_artifact(project, session.id, SPECS) or "",
        project_dir(project),
        settings.knowledge_path,
        project.workflow_sha,
        layers=staging.layers,
        consumers=staging.texts(),
        bundle_files=staging.bundle_texts(),
        profile=effective_profile(project),
    )
    if staging_verdict is not None:
        verdict.merge(staging_verdict)
    return verdict


def write_artifact(
    access: Access,
    session: AgentSession,
    name: str,
    content: str,
    stage: Stage = "scoping",
) -> Verdict:
    """Write an artifact and return its verdict at `stage`.

    Persists even on a failing verdict. The stage is the study's current
    one (see `services.agent.stage`), so specs written once every scoping
    key is settled are judged by the pre-bundle rules. The one refusal is a
    specs.yaml write that rewrites the append-only `runs`: it raises
    ArtifactError before anything persists, since a persisted rewrite would
    erase the history.
    """
    require(access, ProjectRole.EDITOR)
    _require_known(name)
    if name == SPECS:
        refusal = runs_rewrite(read_artifact(session, name), content)
        if refusal is not None:
            raise ArtifactError(refusal)
    (session_dir(session.project, session.id) / name).write_text(content)
    return _check(session, name, content, stage)


def edit_artifact(
    access: Access,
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
    require(access, ProjectRole.EDITOR)
    _require_known(name)
    content = read_artifact(session, name)
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {name}"
        raise ArtifactError(msg)
    if count > 1:
        msg = f"old_string is not unique in {name} ({count} matches), add more context"
        raise ArtifactError(msg)
    new_content = content.replace(old_string, new_string)
    return write_artifact(access, session, name, new_content, stage)


def check_artifacts(session: AgentSession, stage: Stage) -> Verdict:
    """Run the specs check at stage. Read-only, scaffolds specs.yaml on
    first read."""
    read_artifact(session, SPECS)
    sdir = session_dir(session.project, session.id)
    return check_specs(sdir, stage, effective_profile(session.project))
