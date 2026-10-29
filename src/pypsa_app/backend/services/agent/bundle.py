"""Turning a verified bundle into a normal app run.

`submit_bundle` gates a session's `bundle.yaml` against every static check the
harness can run before dispatch (parse, config-static, extraction-static, the
pre-bundle report/specs gates), folds its config changes onto the model's
profile, and dispatches a `kind="bundle"` run through the
same pipeline every other run executes through. `gate_bundle` and
`build_run_spec` are exposed as pure functions so the gate and the run spec
it produces can be exercised without a database.
"""

from __future__ import annotations

import hashlib
import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import yaml

from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    AgentSession,
    BundleRunVerdict,
    Project,
    ProjectRole,
    Run,
    RunJobCauseClass,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.referee.bundle import Bundle, ConfigChange, check_bundle, fold
from pypsa_app.backend.referee.citations import CARRIER_BOOKS
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.extraction import (
    check_extraction_static,
    run_extraction,
)
from pypsa_app.backend.referee.network_asserts import (
    NetworkStage,
    check_network_asserts,
)
from pypsa_app.backend.referee.specs import check_specs, settled_entries
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.agent.artifacts import read_artifact
from pypsa_app.backend.services.agent.model_profile import (
    effective_config,
    render_templates,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.services.runs.backend_sync import is_local_backend
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.runs.record import failed_job_of
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.layout import escape_pattern
from pypsa_app.backend.workdir.networks import (
    ScannedSource,
    record_dest,
    record_matches,
    record_rel_for,
)
from pypsa_app.backend.workdir.paths import (
    MANIFEST_NAME,
    WorkflowNotReadyError,
    bundle_run_file,
    bundle_run_key,
    bundle_run_reldir,
    bundle_run_relfile,
    has_workflow,
    next_bundle_run_index,
    project_dir,
    session_dir,
)
from pypsa_app.backend.workdir.tree import resolve_workdir_file
from pypsa_app.backend.workflows.config import deep_set
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    profile_for_url,
    resolve_workflow,
)

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import ComputeBackendRow
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workflows.profile import WorkflowProfile

logger = logging.getLogger(__name__)

BundleVerdict = Literal["pass", "fail", "infra-error", "transient"]


def _failed_run_verdict(
    run: Run,
) -> tuple[BundleVerdict, str | None, str | None]:
    """Verdict of a run settling without post-run checks, plus the deciding
    job's cause class value and cause text (always set together)."""
    if run.status == RunStatus.CRASHED:
        return "infra-error", None, None
    job = failed_job_of(run)
    if job is None or job.cause_class not in (
        RunJobCauseClass.EXTERNAL_TRANSIENT,
        RunJobCauseClass.SCHEDULER_INFRA,
    ):
        return "fail", None, None
    verdict: BundleVerdict = (
        "transient"
        if job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
        else "infra-error"
    )
    cause = job.cause or f"{job.rule} failed: {job.cause_class.value}"
    return verdict, job.cause_class.value, cause


_NO_CHECKS_STATUSES = frozenset(
    {RunStatus.FAILED, RunStatus.CRASHED, RunStatus.CANCELLED}
)
_CANCELLED_CAUSE = "The run was cancelled before it finished"


@dataclass(frozen=True)
class BundleRunSpec:
    """Everything `submit_bundle` needs to dispatch, already rendered."""

    bundle: Bundle
    model: str
    config_text: str
    targets: list[str]
    verify: list[tuple[str, str]]


def _extraction_declared(bundle: Bundle) -> bool:
    """Whether the newest iteration declares extraction, `check_extraction_static`'s
    own scope. An earlier, already-superseded iteration's extraction never runs."""
    newest = max(bundle.iterations, key=lambda iteration: iteration.id)
    return bool(newest.extraction)


def _network_asserts_declared(bundle: Bundle, profile: WorkflowProfile | None) -> bool:
    """Whether a folded change cites a carrier card, which `check_network_asserts`
    would evaluate against the run's network. Without a knowledge model it
    skips every assert, so nothing is declared then."""
    if profile is None or profile.knowledge_model is None:
        return False
    return any(change.justified_by.book in CARRIER_BOOKS for _a, change in fold(bundle))


def gate_bundle(session: AgentSession) -> Bundle:
    """Every static check a bundle must pass before it can be submitted.

    Raises `UnprocessableError` joining every failing check's fail lines. Nothing is
    written or dispatched here.
    """
    return _gate(session)[0]


def _gate(session: AgentSession) -> tuple[Bundle, WorkflowProfile | None]:
    """`gate_bundle`, plus the profile it resolved from the project's workflow."""
    project = session.project
    sdir = session_dir(project, session.id)
    text = read_artifact(session, "bundle.yaml")

    bundle, verdict = check_bundle(text)
    if bundle is None:
        raise UnprocessableError(verdict.fail_lines())

    model_id, profile = resolve_workflow(project.workflow_url)
    if model_id is not None and model_id != bundle.model:
        verdict.fail(
            "model-mismatch",
            f"bundle model '{bundle.model}' but the project's workflow is '{model_id}'",
        )

    if (
        _extraction_declared(bundle) or _network_asserts_declared(bundle, profile)
    ) and not any(
        stage in _NETWORK_STAGES
        for stage, _ in verify_pairs(profile, bundle.invocation)
    ):
        verdict.fail(
            "verify-missing",
            "the bundle declares extraction or network asserts but no solved or "
            "prepared verify network is declared -- add verify_networks to the "
            "invocation",
        )

    verdict.merge(
        check_config_static(
            bundle,
            project_dir(project),
            settings.knowledge_path,
            specs=settled_entries(read_artifact(session, "specs.yaml")),
            workflow_sha=project.workflow_sha,
            profile=profile,
        )
    )

    for _addr, change in fold(bundle):
        if not isinstance(change, ConfigChange):
            verdict.fail(
                "kind-not-executable",
                f"{change.kind} changes are not executable in this deployment, "
                "config changes only",
            )

    if _extraction_declared(bundle) and not settings.exec_active:
        verdict.fail(
            "extraction-disabled",
            "extraction scripts cannot run in this deployment, drop the "
            "extraction entries",
        )
    verdict.merge(check_extraction_static(bundle, project_dir(project)))

    verdict.merge(check_specs(sdir, "pre-bundle", profile))

    if verdict.failed:
        raise UnprocessableError(verdict.fail_lines())

    return bundle, profile


def build_run_spec(session: AgentSession) -> BundleRunSpec:
    """The bundle's run spec, folded config, rendered targets, and verify pairs.

    Assumes `gate_bundle` already passed. An `UnprocessableError` past this point
    means a target or verify template names a key absent from the effective
    config, not a bundle-gate failure.
    """
    bundle, profile = _gate(session)
    project = session.project
    overlay: dict[str, Any] = {}
    layout = GENERIC_CONFIG
    run_dir_keys: tuple[str, ...] = ()
    if profile is not None:
        overlay = deepcopy(profile.run.base_config)
        layout = profile.config
        run_dir_keys = profile.run.run_dir
    for _addr, change in fold(bundle):
        if isinstance(change, ConfigChange):
            deep_set(overlay, change.payload.key, change.payload.value)
    config_text = yaml.safe_dump(overlay)

    cfg = effective_config(project_dir(project), config_text, layout)
    targets = render_templates(
        run_targets(profile, bundle.invocation), cfg, run_dir_keys
    )
    verify = [
        (stage, rendered)
        for stage, template in verify_pairs(profile, bundle.invocation)
        for rendered in render_templates([template], cfg, run_dir_keys)
    ]
    return BundleRunSpec(
        bundle=bundle,
        model=bundle.model,
        config_text=config_text,
        targets=targets,
        verify=verify,
    )


async def submit_bundle(
    db: Session,
    *,
    access: Access,
    session: AgentSession,
    backend: ComputeBackendRow,
) -> tuple[Run, int]:
    """Gate the session's bundle, materialize its run, and dispatch it.

    A registered project runs in place, a provisioned one runs its pinned
    workflow. Local backend only.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    if not is_local_backend(backend):
        msg = "Bundle runs execute on the local backend only in this phase"
        raise UnprocessableError(msg)

    spec = build_run_spec(session)

    if project.path is not None:
        if not has_workflow(project):
            msg = "registered project directory is unavailable"
            raise UnprocessableError(msg)
        workflow = project.path
    elif project.workflow_url:
        workflow = project.workflow_url
    else:
        raise WorkflowNotReadyError

    index = next_bundle_run_index(project, session.id)
    bundle_run_file(project, session.id, index, "config.yaml").write_text(
        spec.config_text
    )
    configfile = f"{bundle_run_reldir(session.id, index)}/config.yaml"

    params = RunCreateParams(
        workflow=workflow,
        configfile=configfile,
        snakemake_args=spec.targets,
        pull_extra=tuple(f"/{escape_pattern(path)}" for _, path in spec.verify),
        agent_session_id=session.id,
        kind="bundle",
    )
    run = await dispatch_run(db, access=access, backend=backend, params=params)

    bundle_text = read_artifact(session, "bundle.yaml")
    manifest = {
        "version": 1,
        "run_id": str(run.id),
        "index": index,
        "model": spec.model,
        "bundle_sha256": hashlib.sha256(bundle_text.encode()).hexdigest(),
        "configfile": configfile,
        "targets": spec.targets,
        "verify": [{"stage": stage, "path": path} for stage, path in spec.verify],
        "created": datetime.now(UTC).isoformat(),
    }
    bundle_run_file(project, session.id, index, MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2)
    )

    return run, index


def read_manifest(
    project: Project, session_id: uuid.UUID, index: int
) -> dict[str, Any]:
    """A bundle run's manifest, read back from where `submit_bundle` wrote it."""
    path = bundle_run_file(project, session_id, index, MANIFEST_NAME)
    manifest: dict[str, Any] = json.loads(path.read_text())
    return manifest


def _one_fail(code: str, msg: str) -> Verdict:
    verdict = Verdict(checker="bundle-settlement")
    verdict.fail(code, msg)
    return verdict


_NETWORK_STAGES: tuple[NetworkStage, ...] = ("solved", "prepared")


def _verify_file(project: Project, relpath: str) -> Path | None:
    """The verify path resolved inside the project workdir, `None` when missing or
    refused."""
    try:
        resolved = resolve_workdir_file(project, relpath)
    except (NotFoundError, ForbiddenError):
        return None
    return resolved if resolved.is_file() else None


def _pick_network(
    project: Project, verify: list[dict[str, Any]]
) -> tuple[Verdict, tuple[NetworkStage, Path, str] | None]:
    """The assert network, the first existing `solved` verify path, else the
    first existing `prepared` one.

    Every declared path missing on disk earns a warn. A `collected` path is
    never picked, but still counts, so `no-network` means no verify path
    exists at all, not just no solved or prepared one. An empty declaration
    skips the post-run network checks instead.
    """
    checks = Verdict(checker="bundle-settlement")
    if not verify:
        checks.skip(
            "no-network-declared",
            "no verify network declared -- post-run network checks skipped",
        )
        return checks, None
    existing: dict[NetworkStage, list[tuple[str, Path]]] = {
        "solved": [],
        "prepared": [],
    }
    any_existing = False
    for entry in verify:
        stage = entry.get("stage")
        relpath = str(entry.get("path", ""))
        resolved = _verify_file(project, relpath)
        if resolved is not None:
            any_existing = True
            if stage in existing:
                existing[stage].append((relpath, resolved))
        else:
            checks.warn("artifact-missing", relpath)

    for stage in _NETWORK_STAGES:
        if existing[stage]:
            relpath, resolved = existing[stage][0]
            return checks, (stage, resolved, relpath)
    if not any_existing:
        checks.fail("no-network", "no verify network exists in the workdir")
    return checks, None


def _current_record(project: Project, source_path: Path, relpath: str) -> Path | None:
    """The record converted from the source at `source_path`, only when it was
    converted from the source's current stat. `relpath` keys the stamp."""
    try:
        stat = source_path.stat()
    except FileNotFoundError:
        return None
    source = ScannedSource(
        relpath, stat.st_size, stat.st_mtime_ns, record_rel_for(relpath)
    )
    return record_dest(project, relpath) if record_matches(project, source) else None


def _settle_completed(
    project: Project,
    session: AgentSession,
    index: int,
    manifest: dict[str, Any],
) -> tuple[BundleVerdict, Verdict]:
    """Post-run checks for a completed bundle run, cited asserts against the
    picked network, plus extraction when declared and exec is active."""
    bundle_text = read_artifact(session, "bundle.yaml")
    bundle, _parse_verdict = check_bundle(bundle_text)
    if bundle is None:
        return "infra-error", _one_fail(
            "bundle-unparseable", "bundle.yaml no longer parses"
        )

    workdir = project_dir(project)
    checks, picked = _pick_network(project, manifest.get("verify") or [])
    if picked is not None:
        stage, network_path, relpath = picked
        record = _current_record(project, network_path, relpath)
        profile = profile_for_url(project.workflow_url)
        checks.merge(
            check_network_asserts(
                bundle,
                record,
                stage,
                settings.knowledge_path,
                profile.knowledge_model if profile else None,
            )
        )
        if _extraction_declared(bundle):
            if settings.exec_active:
                outdir = bundle_run_file(project, session.id, index, "extraction")
                checks.merge(run_extraction(bundle, workdir, network_path, outdir))
            else:
                checks.skip(
                    "extraction-disabled",
                    "extraction scripts do not run in this deployment",
                )

    verdict: BundleVerdict = "fail" if checks.failed else "pass"
    return verdict, checks


def _resolve_manifest(
    db: Session, run: Run, index: int
) -> tuple[Project, AgentSession, dict[str, Any]] | Verdict:
    """The bundle run's project, session, and manifest, or a single-fail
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
    session = db.get(AgentSession, run.agent_session_id)
    if session is None:
        return _one_fail("session-missing", "run's session no longer exists")
    try:
        manifest = read_manifest(project, session.id, index)
    except Exception:
        logger.warning(
            "Manifest read failed for run %s at index %s", run.id, index, exc_info=True
        )
        return _one_fail(
            "manifest-unreadable",
            f"manifest unreadable: {bundle_run_relfile(index, MANIFEST_NAME)}",
        )
    return project, session, manifest


def _settle_resolved(
    run_id: uuid.UUID,
    project: Project,
    session: AgentSession,
    index: int,
    manifest: dict[str, Any],
) -> tuple[BundleVerdict, Verdict, str | None]:
    """Settle a completed run once its project/session/manifest are in hand."""
    try:
        verdict, checks = _settle_completed(project, session, index, manifest)
    except Exception:  # a checker bug must not break the settlement
        logger.warning(
            "Bundle settlement checks failed for run %s", run_id, exc_info=True
        )
        return (
            "infra-error",
            _one_fail(
                "settlement-error", "internal error while running post-run checks"
            ),
            None,
        )
    return verdict, checks, None


def _no_checks_verdict(run: Run) -> tuple[BundleVerdict, Verdict, str | None]:
    if run.status == RunStatus.CANCELLED:
        return "infra-error", Verdict(checker="bundle-settlement"), _CANCELLED_CAUSE
    verdict, code, cause = _failed_run_verdict(run)
    checks = Verdict(checker="bundle-settlement")
    if code is not None and cause is not None:
        checks.warn(code, cause)
    return verdict, checks, cause


def _compute_verdict(
    db: Session, run: Run
) -> tuple[BundleVerdict, Verdict, str | None]:
    """The verdict, its checks and cause text, for a bundle run.

    Commits after the resolving reads so no transaction spans the checks and
    extraction, which can run for minutes.
    """
    index = bundle_run_key(run.configfile or "")
    if index is None:
        return (
            "infra-error",
            _one_fail("bundle-run-unlinked", "run's configfile is not a bundle run"),
            None,
        )
    resolved = _resolve_manifest(db, run, index)
    if isinstance(resolved, Verdict):
        return "infra-error", resolved, None
    project, session, manifest = resolved
    if run.status in _NO_CHECKS_STATUSES:
        settled = _no_checks_verdict(run)
        db.commit()
        return settled
    # Read everything off `run` first, the commit expires it and a lazy load
    # would reopen a transaction.
    run_id = run.id
    # Load what the checks read, then detach so the commit does not expire it.
    _ = session.project
    db.expunge(session)
    db.expunge(project)
    db.commit()
    return _settle_resolved(run_id, project, session, index, manifest)


def settle_bundle_run(db: Session, run: Run) -> BundleRunVerdict:
    """Post-run settlement for a bundle run, writing or overwriting its
    `BundleRunVerdict` row and flushing it. The caller commits.

    Genuinely total. Any internal error anywhere in the settlement settles
    as "infra-error" with the `settlement-error` finding instead of raising.
    """
    run_id = run.id
    try:
        verdict, checks, cause = _compute_verdict(db, run)
    except Exception:  # the whole settlement body is guarded
        logger.warning("Bundle settlement crashed for run %s", run_id, exc_info=True)
        verdict, cause = "infra-error", None
        checks = _one_fail(
            "settlement-error", "internal error while settling the bundle run"
        )
    return _write_verdict(
        db,
        run_id,
        verdict,
        [finding.model_dump() for finding in checks.findings],
        cause,
    )


def settle_given_up(db: Session, run_id: uuid.UUID, attempts: int) -> None:
    """Settle `infra-error` for a run whose settle job ran out of attempts."""
    _write_verdict(
        db,
        run_id,
        "infra-error",
        [],
        f"settlement gave up after {attempts} attempts",
    )


def _write_verdict(
    db: Session,
    run_id: uuid.UUID,
    verdict: BundleVerdict,
    findings: list[dict[str, Any]],
    cause: str | None,
) -> BundleRunVerdict:
    row = db.get(BundleRunVerdict, run_id)
    if row is None:
        row = BundleRunVerdict(run_id=run_id)
        db.add(row)
    row.verdict = verdict
    row.findings = findings
    row.cause = cause
    row.settled_at = utcnow()
    db.flush()
    return row


__all__ = [
    "BundleRunSpec",
    "BundleVerdict",
    "build_run_spec",
    "gate_bundle",
    "read_manifest",
    "settle_bundle_run",
    "settle_given_up",
    "submit_bundle",
]
