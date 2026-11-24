"""Turning a gated bundle into a normal app run.

`submit_bundle` gates the study's draft, folds its changes onto the profile's
base config into `runs/<run_id>/config.yaml`, and dispatches a run linked to the
study through the pipeline every other run executes through. The `StudyRun` row
rides in the run's own commit.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole, Run, StudyRun, utcnow
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.runs.backend_sync import is_local_backend
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study
from pypsa_app.backend.services.study.review import review_refusal
from pypsa_app.backend.services.study.run_spec import RunSpec, build_run_spec
from pypsa_app.backend.workdir.layout import escape_pattern
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    has_workflow,
    project_dir,
    study_run_config_file,
    study_run_configfile,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, ComputeBackendRow
    from pypsa_app.backend.services.access.policy import Access


@dataclass(frozen=True)
class Submitted:
    """The dispatched run, its spec and the study's submission count."""

    run: Run
    spec: RunSpec
    ordinal: int


async def submit_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    backend: ComputeBackendRow,
    *,
    require_review: bool,
) -> Submitted:
    """Gate the study's draft, write its config and dispatch the run.

    A registered project runs in place, a provisioned one runs its pinned
    workflow. Local backend only. A failing gate raises `UnprocessableError`
    with its fail lines and dispatches nothing. With `require_review`, a missing,
    stale or blocked review refuses the same way.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    if not is_local_backend(backend):
        msg = "Study runs execute on the local backend only in this phase"
        raise UnprocessableError(msg)

    if project.path is not None:
        if not has_workflow(project):
            msg = "registered project directory is unavailable"
            raise UnprocessableError(msg)
        workflow = project.path
    elif has_workflow(project) and project.workflow_url:
        workflow = project.workflow_url
    else:
        raise WorkflowNotReadyError

    study = open_study(db, session)
    gated = gate(db, study, project)
    if gated.bundle is None or gated.verdict.failed:
        raise UnprocessableError(gated.verdict.fail_lines())
    if require_review and (refusal := review_refusal(study)) is not None:
        raise UnprocessableError(refusal)
    bundle = gated.bundle
    spec = build_run_spec(project_dir(project), gated.profile, bundle)

    run_id = uuid.uuid4()
    study_run_config_file(project, session.id, run_id).write_text(spec.config_text)

    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[network.model_dump(mode="json") for network in spec.verify],
        trigger=bundle.trigger.kind if bundle.trigger is not None else None,
        review=study.review,
        submitted_at=utcnow(),
    )
    params = RunCreateParams(
        workflow=workflow,
        configfile=study_run_configfile(session.id, run_id),
        snakemake_args=spec.targets,
        pull_extra=tuple(f"/{escape_pattern(n.path)}" for n in spec.verify),
        agent_session_id=session.id,
        run_id=run_id,
        study_run=study_run,
    )
    run = await dispatch_run(db, access=access, backend=backend, params=params)

    ordinal = db.execute(
        select(func.count()).select_from(StudyRun).where(StudyRun.study_id == study.id)
    ).scalar_one()
    return Submitted(run=run, spec=spec, ordinal=ordinal)


__all__ = ["Submitted", "submit_bundle"]
