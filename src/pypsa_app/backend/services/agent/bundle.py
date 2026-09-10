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
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import yaml

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.referee.bundle import Bundle, ConfigChange, check_bundle, fold
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.extraction import (
    check_extraction_static,
    run_extraction,
)
from pypsa_app.backend.referee.network_asserts import (
    NetworkStage,
    check_network_asserts,
)
from pypsa_app.backend.referee.report import check_report
from pypsa_app.backend.referee.tracker import check_tracker, settled_value
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.agent.artifacts import read_artifact
from pypsa_app.backend.services.agent.baseline_profile import (
    DEFAULT_VARIANT,
    deep_set,
    effective_config,
    load_profile,
    read_variant,
    render_templates,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.project_workdir import (
    SESSION_RUNS_DIR,
    bundle_run_dir,
    bundle_run_reldir,
    has_workflow_clone,
    next_bundle_run_index,
    project_dir,
    session_dir,
)
from pypsa_app.backend.services.run_dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.settings import settings
from pypsa_app.constants import APP_DIR_NAME

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, SnakedispatchBackend, User
    from pypsa_app.backend.referee.bundle import ModelName

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
BundleVerdict = Literal["pass", "fail", "infra-error"]

# Terminal statuses that settle without post-run checks. The run never
# produced artifacts to check, and the resume's existing log tail already
# carries the failure detail.
_NO_CHECKS_VERDICT: dict[RunStatus, BundleVerdict] = {
    RunStatus.FAILED: "fail",
    RunStatus.CRASHED: "infra-error",
}

_BUNDLE_CONFIGFILE_RE = re.compile(
    rf"{re.escape(APP_DIR_NAME)}/sessions/[^/]+/{re.escape(SESSION_RUNS_DIR)}"
    r"/(\d+)/config\.yaml"
)


class BundleError(DomainError):
    """A bundle could not be submitted. Client-facing, so the message is
    fail lines or a plain sentence, never a filesystem path."""

    status_code = 422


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
    own scope. An earlier, already-superseded iteration's extraction never runs."""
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

    verdict.merge(
        check_report(sdir, "pre-bundle", knowledge_root=settings.knowledge_path)
    )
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
    """The bundle's run spec, folded config, rendered targets, and verify pairs.

    Assumes `gate_bundle` already passed. A `ProfileError` past this point
    means a target or verify template names a key absent from the effective
    config, not a bundle-gate failure.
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

    Mirrors `ensure_baseline`'s workflow handling. A registered project runs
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


def bundle_run_index_from_configfile(configfile: str) -> int | None:
    """The `<k>` a bundle run's configfile encodes, `None` on any other shape."""
    match = _BUNDLE_CONFIGFILE_RE.fullmatch(configfile)
    return int(match.group(1)) if match else None


def _manifest_relpath(index: int) -> str:
    """A bundle run's manifest path, relative to its session dir."""
    return f"{SESSION_RUNS_DIR}/{index}/{MANIFEST_NAME}"


def _one_fail(code: str, msg: str) -> Verdict:
    verdict = Verdict(checker="bundle-settlement")
    verdict.fail(code, msg)
    return verdict


def _verdict_block(
    verdict: BundleVerdict, checks: Verdict | None, manifest_relpath: str | None
) -> str:
    lines = [f"Bundle verdict: {verdict}"]
    if verdict != "pass" and checks is not None and checks.findings:
        lines.append(checks.fail_lines())
    if manifest_relpath is not None:
        lines.append(f"Manifest: {manifest_relpath} (session artifact)")
    return "\n".join(lines)


_NETWORK_STAGES: tuple[NetworkStage, ...] = ("solved", "prepared")


def _pick_network(
    workdir: Path, verify: list[dict[str, Any]]
) -> tuple[Verdict, tuple[NetworkStage, str] | None]:
    """The assert network, the first existing `solved` verify path, else the
    first existing `prepared` one.

    Every declared path missing on disk earns a warn. A `collected` path is
    never picked, but still counts, so `no-network` means no verify path
    exists at all, not just no solved or prepared one.
    """
    checks = Verdict(checker="bundle-settlement")
    existing: dict[NetworkStage, list[str]] = {"solved": [], "prepared": []}
    any_existing = False
    for entry in verify:
        stage = entry.get("stage")
        relpath = str(entry.get("path", ""))
        if (workdir / relpath).is_file():
            any_existing = True
            if stage in existing:
                existing[stage].append(relpath)
        else:
            checks.warn("artifact-missing", relpath)

    for stage in _NETWORK_STAGES:
        if existing[stage]:
            return checks, (stage, existing[stage][0])
    if not any_existing:
        checks.fail("no-network", "no verify network exists in the workdir")
    return checks, None


def _settle_completed(
    project: Project, session_id: uuid.UUID, index: int, manifest: dict[str, Any]
) -> tuple[BundleVerdict, Verdict]:
    """Post-run checks for a completed bundle run, cited asserts against the
    picked network, plus extraction when declared and exec is active."""
    bundle_text = read_artifact(project, session_id, "bundle.yaml")
    bundle, _parse_verdict = check_bundle(bundle_text)
    if bundle is None:
        return "infra-error", _one_fail(
            "bundle-unparseable", "bundle.yaml no longer parses"
        )

    workdir = project_dir(project)
    checks, picked = _pick_network(workdir, manifest.get("verify") or [])
    if picked is not None:
        stage, relpath = picked
        network_path = workdir / relpath
        checks.merge(
            check_network_asserts(bundle, network_path, stage, settings.knowledge_path)
        )
        if _extraction_declared(bundle):
            if settings.agent_exec_active:
                outdir = bundle_run_dir(project, session_id, index) / "extraction"
                checks.merge(run_extraction(bundle, workdir, network_path, outdir))
            else:
                checks.skip(
                    "extraction-disabled",
                    "extraction scripts do not run in this deployment",
                )

    verdict: BundleVerdict = "fail" if checks.failed else "pass"
    return verdict, checks


def _write_manifest_verdict(
    project: Project,
    session_id: uuid.UUID,
    index: int,
    manifest: dict[str, Any],
    verdict: BundleVerdict,
    checks: Verdict,
) -> None:
    manifest["verdict"] = verdict
    manifest["findings"] = [finding.model_dump() for finding in checks.findings]
    manifest["settled_at"] = datetime.now(UTC).isoformat()
    path = bundle_run_dir(project, session_id, index) / MANIFEST_NAME
    path.write_text(json.dumps(manifest, indent=2))


def _resolve_manifest(
    db: Session, run: Run, index: int
) -> tuple[Project, uuid.UUID, dict[str, Any]] | Verdict:
    """The bundle run's project, session id, and manifest, or a single-fail
    Verdict naming what went wrong.

    Reading the manifest walks through the project's workdir (a provisioned
    project's checkout may not be materialized, a manifest may be corrupt),
    so this catches broadly. Anything short of a clean read settles the same
    way, named by the manifest's session-relative path only.
    """
    if run.project_id is None or run.agent_session_id is None:
        return _one_fail("bundle-run-unlinked", "run is missing its project or session")
    project = db.get(Project, run.project_id)
    if project is None:
        return _one_fail("project-missing", "run's project no longer exists")
    session_id = run.agent_session_id
    try:
        manifest = read_manifest(project, session_id, index)
    except Exception:
        logger.warning(
            "Manifest read failed for run %s at index %s", run.id, index, exc_info=True
        )
        return _one_fail(
            "manifest-unreadable", f"manifest unreadable: {_manifest_relpath(index)}"
        )
    return project, session_id, manifest


def _settle_resolved(
    run: Run,
    project: Project,
    session_id: uuid.UUID,
    index: int,
    manifest: dict[str, Any],
) -> str:
    """Determine the verdict, rewrite the manifest, and render the text
    block, once the run's project/session/manifest are all in hand."""
    try:
        if run.status in _NO_CHECKS_VERDICT:
            verdict: BundleVerdict = _NO_CHECKS_VERDICT[run.status]
            checks = Verdict(checker="bundle-settlement")
        else:
            verdict, checks = _settle_completed(project, session_id, index, manifest)
    except Exception:  # a checker bug must not break the resume
        logger.warning(
            "Bundle settlement checks failed for run %s", run.id, exc_info=True
        )
        verdict = "infra-error"
        checks = _one_fail(
            "settlement-error", "internal error while running post-run checks"
        )

    try:
        _write_manifest_verdict(project, session_id, index, manifest, verdict, checks)
    except Exception:  # the verdict still reaches the chat
        logger.warning("Manifest rewrite failed for run %s", run.id, exc_info=True)

    return _verdict_block(verdict, checks, _manifest_relpath(index))


@dataclass(frozen=True)
class BundleRunNetwork:
    """A settled bundle run's network and the baseline it compares against."""

    network_path: str
    model: str
    variant: str


def bundle_run_network(db: Session, run: Run) -> BundleRunNetwork | None:
    """The workdir-relative network a bundle run produced, with its manifest's
    model and variant, or None when the run is not a completed bundle run or
    nothing it declared exists on disk."""
    if (
        run.kind != "bundle"
        or run.status != RunStatus.COMPLETED
        or run.configfile is None
    ):
        return None
    index = bundle_run_index_from_configfile(run.configfile)
    if index is None:
        return None
    resolved = _resolve_manifest(db, run, index)
    if isinstance(resolved, Verdict):
        return None
    project, _session_id, manifest = resolved
    _checks, picked = _pick_network(project_dir(project), manifest.get("verify") or [])
    if picked is None:
        return None
    return BundleRunNetwork(
        network_path=picked[1],
        model=str(manifest.get("model", "pypsa-eur")),
        variant=str(manifest.get("variant", "config.yaml")),
    )


def settle_bundle_run(db: Session, run: Run) -> str:
    """Post-run settlement for a bundle run, checks, manifest rewrite, and
    the resume text block reporting the verdict.

    Genuinely total. Any internal error anywhere in the settlement settles
    as "infra-error" with a one-line reason instead of raising, so a
    settlement bug never breaks the resume sweep.
    """
    index = bundle_run_index_from_configfile(run.configfile or "")
    manifest_relpath = _manifest_relpath(index) if index is not None else None
    try:
        if index is None:
            return _verdict_block(
                "infra-error",
                _one_fail(
                    "bundle-run-unlinked", "run's configfile is not a bundle run"
                ),
                manifest_relpath,
            )

        resolved = _resolve_manifest(db, run, index)
        if isinstance(resolved, Verdict):
            return _verdict_block("infra-error", resolved, manifest_relpath)
        project, session_id, manifest = resolved

        return _settle_resolved(run, project, session_id, index, manifest)
    except Exception:  # the whole settlement body is guarded
        logger.warning("Bundle settlement crashed for run %s", run.id, exc_info=True)
        return _verdict_block(
            "infra-error",
            _one_fail(
                "settlement-error", "internal error while settling the bundle run"
            ),
            manifest_relpath,
        )


__all__ = [
    "MANIFEST_NAME",
    "BundleError",
    "BundleRunSpec",
    "BundleVerdict",
    "build_run_spec",
    "bundle_run_index_from_configfile",
    "gate_bundle",
    "read_manifest",
    "settle_bundle_run",
    "submit_bundle",
]
