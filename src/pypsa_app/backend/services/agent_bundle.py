"""Turning a verified bundle into a normal app run.

`submit_bundle` gates a session's `bundle.yaml` against every static check the
harness can run before dispatch (parse, config-static, extraction-static, the
pre-bundle report/tracker gates), folds its config changes onto the tracker's
settled baseline variant, and dispatches a `kind="bundle"` run through the
same pipeline every other run executes through. `gate_bundle` and
`build_run_spec` are exposed as pure functions so the gate and the run spec
it produces can be exercised without a database.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.referee.bundle import Bundle, ConfigChange, check_bundle, fold
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.extraction import check_extraction_static
from pypsa_app.backend.referee.report import check_report
from pypsa_app.backend.referee.tracker import check_tracker, settled_value
from pypsa_app.backend.services.agent_artifacts import read_artifact
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.baseline_profile import (
    DEFAULT_VARIANT,
    deep_set,
    effective_config,
    load_profile,
    read_variant,
    render_templates,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.services.project_workdir import (
    bundle_run_dir,
    bundle_run_reldir,
    has_workflow_clone,
    next_bundle_run_index,
    project_dir,
    session_dir,
)
from pypsa_app.backend.services.run_dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import (
        AgentSession,
        Project,
        Run,
        SnakedispatchBackend,
        User,
    )
    from pypsa_app.backend.referee.bundle import ModelName

MANIFEST_NAME = "manifest.json"


class BundleError(Exception):
    """A bundle could not be submitted. Client-facing: fail lines only, or a
    plain sentence -- never a filesystem path."""


@dataclass(frozen=True)
class BundleRunSpec:
    """Everything `submit_bundle` needs to dispatch, already rendered."""

    bundle: Bundle
    model: ModelName
    variant: str
    config_text: str
    targets: list[str]
    verify: list[tuple[str, str]]


def _extraction_declared(bundle: Bundle) -> bool:
    """Whether the newest iteration declares extraction, `check_extraction_static`'s
    own scope: extraction in an earlier, already-superseded iteration never runs."""
    newest = max(bundle.iterations, key=lambda iteration: iteration.id)
    return bool(newest.extraction)


def gate_bundle(project: Project, session_id: uuid.UUID) -> tuple[Bundle, str]:
    """Every static check a bundle must pass before it can be submitted.

    Raises `BundleError` joining every failing check's fail lines. Nothing is
    written or dispatched here.
    """
    sdir = session_dir(project, session_id)
    text = read_artifact(project, session_id, "bundle.yaml")

    bundle, verdict = check_bundle(text)
    if bundle is None:
        raise BundleError(verdict.fail_lines())

    verdict.merge(
        check_config_static(bundle, project_dir(project), settings.knowledge_path)
    )

    for _addr, change in fold(bundle):
        if not isinstance(change, ConfigChange):
            verdict.fail(
                "kind-not-executable",
                f"{change.kind} changes are not executable in this deployment, "
                "config changes only",
            )

    if _extraction_declared(bundle) and not settings.agent_exec_active:
        verdict.fail(
            "extraction-disabled",
            "extraction scripts cannot run in this deployment, drop the "
            "extraction entries",
        )
    verdict.merge(check_extraction_static(bundle, project_dir(project)))

    verdict.merge(check_report(sdir, "pre-bundle"))
    verdict.merge(check_tracker(sdir, "pre-bundle"))

    if verdict.failed:
        raise BundleError(verdict.fail_lines())

    tracker_text = read_artifact(project, session_id, "tracker.yaml")
    raw_variant = settled_value(tracker_text, "resolution_variant")
    variant = DEFAULT_VARIANT if raw_variant == "default" else str(raw_variant)
    return bundle, variant


def build_run_spec(
    project: Project, session_id: uuid.UUID, knowledge_root: Path
) -> BundleRunSpec:
    """The bundle's run spec: folded config, rendered targets and verify pairs.

    Assumes `gate_bundle` passes -- a `ProfileError` past this point means a
    target or verify template names a key absent from the effective config,
    not a bundle-gate failure.
    """
    bundle, variant = gate_bundle(project, session_id)
    profile = load_profile(knowledge_root, bundle.model)
    overlay = yaml.safe_load(read_variant(knowledge_root, bundle.model, variant)) or {}
    for _addr, change in fold(bundle):
        if isinstance(change, ConfigChange):
            deep_set(overlay, change.payload.key, change.payload.value)
    config_text = yaml.safe_dump(overlay)

    cfg = effective_config(project_dir(project), config_text)
    targets = render_templates(run_targets(profile, bundle.invocation), cfg)
    verify = [
        (stage, rendered)
        for stage, template in verify_pairs(profile, bundle.invocation)
        for rendered in render_templates([template], cfg)
    ]
    return BundleRunSpec(
        bundle=bundle,
        model=bundle.model,
        variant=variant,
        config_text=config_text,
        targets=targets,
        verify=verify,
    )


async def submit_bundle(
    db: Session,
    *,
    user: User,
    session: AgentSession,
    project: Project,
    backend: SnakedispatchBackend,
) -> tuple[Run, int]:
    """Gate the session's bundle, materialize its run, and dispatch it.

    Mirrors `ensure_baseline`'s workflow handling: a registered project runs
    in place, a provisioned one runs its pinned workflow. Local backend only,
    same restriction baseline runs carry.
    """
    if backend.url != LOCAL_BACKEND_URL:
        msg = "Bundle runs execute on the local backend only in this phase"
        raise BundleError(msg)

    spec = build_run_spec(project, session.id, settings.knowledge_path)

    index = next_bundle_run_index(project, session.id)
    run_dir = bundle_run_dir(project, session.id, index)
    run_dir.joinpath("config.yaml").write_text(spec.config_text)
    configfile = f"{bundle_run_reldir(session.id, index)}/config.yaml"

    if project.path is not None:
        if not has_workflow_clone(project):
            msg = "registered project directory is unavailable"
            raise BundleError(msg)
        workflow = project.path
    elif project.workflow_url:
        workflow = project.workflow_url
    else:
        msg = "Project has no workflow pinned; call create_workspace first"
        raise BundleError(msg)

    params = RunCreateParams(
        workflow=workflow,
        configfile=configfile,
        snakemake_args=spec.targets,
        agent_session_id=session.id,
        kind="bundle",
    )
    run = await dispatch_run(
        db, user=user, project=project, backend=backend, params=params
    )

    bundle_text = read_artifact(project, session.id, "bundle.yaml")
    manifest = {
        "version": 1,
        "run_id": str(run.id),
        "index": index,
        "model": spec.model,
        "variant": spec.variant,
        "bundle_sha256": hashlib.sha256(bundle_text.encode()).hexdigest(),
        "configfile": configfile,
        "targets": spec.targets,
        "verify": [{"stage": stage, "path": path} for stage, path in spec.verify],
        "created": datetime.now(UTC).isoformat(),
    }
    run_dir.joinpath(MANIFEST_NAME).write_text(json.dumps(manifest, indent=2))

    return run, index


def read_manifest(
    project: Project, session_id: uuid.UUID, index: int
) -> dict[str, Any]:
    """A bundle run's manifest, read back from where `submit_bundle` wrote it."""
    path = bundle_run_dir(project, session_id, index) / MANIFEST_NAME
    manifest: dict[str, Any] = json.loads(path.read_text())
    return manifest


__all__ = [
    "MANIFEST_NAME",
    "BundleError",
    "BundleRunSpec",
    "build_run_spec",
    "gate_bundle",
    "read_manifest",
    "submit_bundle",
]
