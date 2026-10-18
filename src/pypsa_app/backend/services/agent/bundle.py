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
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

import yaml

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.layout import escape_pattern
from pypsa_app.backend.kernel.workdir import (
    SESSION_RUNS_DIR,
    ScannedSource,
    WorkflowNotReadyError,
    bundle_run_dir,
    bundle_run_reldir,
    has_workflow,
    next_bundle_run_index,
    project_dir,
    record_dest,
    record_matches,
    record_rel_for,
    session_dir,
)
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectRole,
    Run,
    RunJobCauseClass,
    RunStatus,
)
from pypsa_app.backend.policy import require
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
from pypsa_app.backend.services.agent.artifacts import read_artifact
from pypsa_app.backend.services.agent.model_profile import (
    deep_set,
    effective_config,
    render_templates,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.services.runs.backend_registry import is_local_backend
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.runs.record import failed_job_of
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    profile_for_url,
    resolve_workflow,
)
from runner.control import APP_DIR

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import ComputeBackendRow
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.workflows.profile import WorkflowProfile

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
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


_NO_CHECKS_STATUSES = frozenset({RunStatus.FAILED, RunStatus.CRASHED})

_BUNDLE_CONFIGFILE_RE = re.compile(
    rf"{re.escape(APP_DIR)}/sessions/[^/]+/{re.escape(SESSION_RUNS_DIR)}"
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

    Raises `BundleError` joining every failing check's fail lines. Nothing is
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
        raise BundleError(verdict.fail_lines())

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
        raise BundleError(verdict.fail_lines())

    return bundle, profile


def build_run_spec(session: AgentSession) -> BundleRunSpec:
    """The bundle's run spec, folded config, rendered targets, and verify pairs.

    Assumes `gate_bundle` already passed. A `ProfileError` past this point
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
        raise BundleError(msg)

    spec = build_run_spec(session)

    if project.path is not None:
        if not has_workflow(project):
            msg = "registered project directory is unavailable"
            raise BundleError(msg)
        workflow = project.path
    elif project.workflow_url:
        workflow = project.workflow_url
    else:
        raise WorkflowNotReadyError

    index = next_bundle_run_index(project, session.id)
    run_dir = bundle_run_dir(project, session.id, index)
    run_dir.joinpath("config.yaml").write_text(spec.config_text)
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


_VERDICT_PREFIX = "Bundle verdict: "


def bundle_verdict(text: str) -> BundleVerdict | None:
    """The verdict named by the header line of a `verdict_block`, else None."""
    first = text.split("\n", 1)[0]
    value = first.removeprefix(_VERDICT_PREFIX)
    if value != first and value in get_args(BundleVerdict):
        return cast("BundleVerdict", value)
    return None


def verdict_block(
    verdict: BundleVerdict,
    checks: Verdict | None,
    manifest_relpath: str | None,
    cause: str | None = None,
) -> str:
    lines = [f"{_VERDICT_PREFIX}{verdict}"]
    if cause:
        lines.append(f"Cause: {cause}")
    elif verdict != "pass" and checks is not None and checks.findings:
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


def _current_record(project: Project, workdir: Path, relpath: str) -> Path | None:
    """The record converted from the source at `relpath`, only when it was
    converted from the source's current stat."""
    try:
        stat = (workdir / relpath).stat()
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
    checks, picked = _pick_network(workdir, manifest.get("verify") or [])
    if picked is not None:
        stage, relpath = picked
        network_path = workdir / relpath
        record = _current_record(project, workdir, relpath)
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
                outdir = bundle_run_dir(project, session.id, index) / "extraction"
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
            "manifest-unreadable", f"manifest unreadable: {_manifest_relpath(index)}"
        )
    return project, session, manifest


def _settle_resolved(
    run: Run,
    project: Project,
    session: AgentSession,
    index: int,
    manifest: dict[str, Any],
) -> str:
    """Determine the verdict, rewrite the manifest, and render the text
    block, once the run's project/session/manifest are all in hand."""
    cause: str | None = None
    try:
        if run.status in _NO_CHECKS_STATUSES:
            verdict, code, cause = _failed_run_verdict(run)
            checks = Verdict(checker="bundle-settlement")
            if code is not None and cause is not None:
                checks.warn(code, cause)
        else:
            verdict, checks = _settle_completed(project, session, index, manifest)
    except Exception:  # a checker bug must not break the resume
        logger.warning(
            "Bundle settlement checks failed for run %s", run.id, exc_info=True
        )
        verdict = "infra-error"
        cause = None
        checks = _one_fail(
            "settlement-error", "internal error while running post-run checks"
        )

    try:
        _write_manifest_verdict(project, session.id, index, manifest, verdict, checks)
    except Exception:  # the verdict still reaches the chat
        logger.warning("Manifest rewrite failed for run %s", run.id, exc_info=True)

    return verdict_block(verdict, checks, _manifest_relpath(index), cause)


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
            return verdict_block(
                "infra-error",
                _one_fail(
                    "bundle-run-unlinked", "run's configfile is not a bundle run"
                ),
                manifest_relpath,
            )

        resolved = _resolve_manifest(db, run, index)
        if isinstance(resolved, Verdict):
            return verdict_block("infra-error", resolved, manifest_relpath)
        project, session, manifest = resolved

        return _settle_resolved(run, project, session, index, manifest)
    except Exception:  # the whole settlement body is guarded
        logger.warning("Bundle settlement crashed for run %s", run.id, exc_info=True)
        return verdict_block(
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
    "bundle_verdict",
    "gate_bundle",
    "read_manifest",
    "settle_bundle_run",
    "submit_bundle",
    "verdict_block",
]
