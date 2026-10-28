"""Turning a verified bundle into the study's run: one submission, one DAG.

`submit_bundle` gates a session's `bundle.yaml` against every static check
the harness can run before dispatch (structure, the staged files computed
from the cited methods' payloads and the bundle's own changes, config-static
with the payload fragments and method entries folded in, the frame against
the specs, extraction-static, the pre-bundle specs gate; the Project report
is never a gate), folds it the way upstream pypsa-eur runs several scenarios, and
dispatches ONE `kind="bundle"` run through the same pipeline every other run
executes through. The workflow checkout is never written: the staged files
(`services/agent/staging.py`) are written only into the submission's own
directory, and reach the run through its configfile (`custom_rules` lists
the staged rule files, `run.prefix` namespaces the outputs). The fold is
deterministic from the artifacts: one base config (the payload fragments,
the model profile's deployment overlay, the cited methods' config entries,
the bundle's common changes, then the harness's own `run:` block,
`custom_rules` and data keys) and one scenarios file, a flat mapping of
scenario name to the partial config its own changes make. pypsa-eur reads
`run.name` as the list of scenarios, `run.scenarios.file` as that mapping,
builds one DAG with a `{run}` wildcard on every per-scenario path, and
shares the pre-composition resources or not as `run.shared_resources`
says; that policy is the harness's judgment (`model_profile.sharing_decision`),
never the model's. `gate_bundle`, `build_submission` and
`preview_submission` are pure over the artifacts so the fold can be
exercised, and previewed by the Runner, without a database or a dispatch.

The scenario names, their verify paths and their verdicts live in the
submission's manifest; the run's configfile path encodes only the
submission index. Two submissions on one project serialize on the run
flow's project lease, so a second waits QUEUED instead of being refused.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

import yaml
from sqlalchemy import select

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.layout import escape_pattern
from pypsa_app.backend.kernel.workdir import (
    MANIFEST_NAME,
    SESSION_RUNS_DIR,
    SUBMISSION_CONFIG,
    SUBMISSION_SCENARIOS,
    BundleRunKey,
    ScannedSource,
    bundle_run_key,
    next_submission_index,
    project_dir,
    record_dest,
    record_matches,
    record_rel_for,
    session_dir,
    submission_dir,
    submission_file_relpath,
    submission_prefix,
    submission_reldir,
    write_submission_file,
)
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Run,
    RunJobCauseClass,
    RunStatus,
)
from pypsa_app.backend.policy import require
from pypsa_app.backend.referee.bundle import (
    DEFAULT_SCENARIO,
    Bundle,
    ConfigChange,
    Scenario,
    check_bundle,
    effective_scenarios,
    fold,
    fold_scenario,
    scenario_iteration_id,
)
from pypsa_app.backend.referee.bundle_static import check_bundle_static
from pypsa_app.backend.referee.citations import knowledge_available
from pypsa_app.backend.referee.extraction import (
    check_extraction_static,
    run_extraction,
)
from pypsa_app.backend.referee.methods import method_config_changes
from pypsa_app.backend.referee.network_asserts import (
    NetworkStage,
    check_network_asserts,
)
from pypsa_app.backend.referee.scenario_effects import (
    RELAYED_WARN_CODES,
    check_scenario_effects,
)
from pypsa_app.backend.referee.specs import check_specs, settled_entries
from pypsa_app.backend.referee.verdict import Finding, Verdict
from pypsa_app.backend.services.agent.artifacts import (
    peek_session_artifact,
    read_session_artifact,
)
from pypsa_app.backend.services.agent.model_profile import (
    ModelProfile,
    SharingDecision,
    deep_merge,
    deep_set,
    effective_config,
    load_profile,
    prefixed,
    render_templates,
    run_targets,
    scenario_config,
    sharing_decision,
    verify_pairs,
)
from pypsa_app.backend.services.agent.staging import (
    Staging,
    empty_staging,
    needs_staging,
    stage_submission,
)
from pypsa_app.backend.services.runs.backend_registry import (
    BackendRegistry,
    is_local_backend,
)
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.record import failed_job_of
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.profile import profile_for_url, resolve_workflow

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from agent_contract.knowledge import Model
    from pypsa_app.backend.models import AgentSession, ComputeBackendRow, User
    from pypsa_app.backend.policy import Access

logger = logging.getLogger(__name__)

MANIFEST_VERSION = 5
BundleVerdict = Literal["pass", "fail", "infra-error", "transient"]


def _failed_run_verdict(
    run: Run,
) -> tuple[BundleVerdict, str | None, str | None]:
    """Verdict of a failed run's deciding job when an outage, not the study,
    failed it, plus that job's cause class value and cause text (always set
    together); ("fail", None, None) otherwise."""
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


# A crashed run never produced artifacts to check, and the resume's existing
# log tail already carries the failure detail. A failed run is checked
# scenario by scenario: with --keep-going the other scenarios may have
# finished, and each earns its own verdict.
_CRASHED: frozenset[RunStatus] = frozenset({RunStatus.CRASHED})


class BundleError(DomainError):
    """A bundle could not be submitted. Client-facing, so the message is
    fail lines or a plain sentence, never a filesystem path."""

    status_code = 422


@dataclass(frozen=True)
class GatedBundle:
    """A bundle that passed every static gate, with the specs it agrees
    with and the files staged for it."""

    bundle: Bundle
    specs: dict[str, Any]
    staging: Staging


@dataclass(frozen=True)
class ScenarioSpec:
    """One scenario of the submission: its overrides and what it builds."""

    name: str
    # The partial config the scenarios file carries under the name, nested.
    overrides: dict[str, Any]
    targets: list[str]
    verify: list[tuple[str, str]]


@dataclass(frozen=True)
class BundleSubmission:
    """A gated bundle folded into the one run it dispatches."""

    bundle: Bundle
    model: str
    methods: list[str]
    # The submission index the files are addressed under.
    index: int
    config: dict[str, Any]
    config_text: str
    # In run.name order: the specs' order, the reference first.
    scenarios: list[ScenarioSpec]
    scenarios_text: str
    sharing: SharingDecision
    # Every scenario's targets, scenario order, deduplicated.
    targets: list[str]
    # The profile's flags plus the targets, what the run hands snakemake.
    snakemake_args: list[str]
    # Workdir-relative.
    configfile: str
    scenarios_file: str
    # Empty for a config-only study.
    staging: Staging


@dataclass(frozen=True)
class BundlePreview:
    """What `submit_bundle` would do, without doing it: the merged gate and
    fold verdict, and the submission when nothing failed."""

    verdict: Verdict
    submission: BundleSubmission | None


def _extraction_declared(bundle: Bundle) -> bool:
    """Whether the newest iteration declares extraction, `check_extraction_static`'s
    own scope. An earlier, already-superseded iteration's extraction never runs."""
    newest = max(bundle.iterations, key=lambda iteration: iteration.id)
    return bool(newest.extraction)


# ── gate ─────────────────────────────────────────────────────────────────────


def stage_for(
    project: Project, session_id: uuid.UUID, bundle: Bundle
) -> tuple[Staging, Verdict]:
    """The files a bundle stages, or an empty staging without a finding when
    the bundle cites no method and holds no non-config change."""
    if not needs_staging(bundle):
        return empty_staging(project.workflow_sha or ""), Verdict(checker="staging")
    return stage_submission(project, session_id, bundle, settings.knowledge_path)


def _gate(
    project: Project, session_id: uuid.UUID
) -> tuple[Bundle | None, Verdict, str | None, Staging]:
    """Every static check a bundle must pass before it can be submitted, as
    a verdict: the parsed bundle (None when it does not parse), the merged
    findings, the specs text and the staged files. Nothing is written
    or dispatched here. The Project report is not gated: the interview
    settles a study in specs.yaml alone.
    """
    sdir = session_dir(project, session_id)
    text = read_session_artifact(project, session_id, "bundle.yaml")
    specs_text = peek_session_artifact(project, session_id, "specs.yaml")

    parsed, parse_verdict = check_bundle(text)
    if parsed is None:
        return None, parse_verdict, specs_text, empty_staging("")
    staging, staging_verdict = stage_for(project, session_id, parsed)

    resolved = resolve_workflow(project.workflow_url)
    bundle, verdict = check_bundle_static(
        text,
        specs_text,
        project_dir(project),
        settings.knowledge_path,
        project.workflow_sha,
        layers=staging.layers,
        consumers=staging.texts(),
        bundle_files=staging.bundle_texts(),
        profile=resolved.profile,
    )
    verdict.merge(staging_verdict)
    if bundle is None:
        return None, verdict, specs_text, staging

    if resolved.model_id is not None and resolved.model_id != bundle.model:
        verdict.fail(
            "model-mismatch",
            f"bundle model '{bundle.model}' but the project's workflow is "
            f"'{resolved.model_id}'",
        )

    if _extraction_declared(bundle) and not settings.exec_active:
        verdict.fail(
            "extraction-disabled",
            "extraction scripts cannot run in this deployment, drop the "
            "extraction entries",
        )
    verdict.merge(check_extraction_static(bundle, project_dir(project)))

    verdict.merge(check_specs(sdir, "pre-bundle", resolved.profile))
    return bundle, verdict, specs_text, staging


def gate_bundle(project: Project, session_id: uuid.UUID) -> GatedBundle:
    """`_gate`, raising `BundleError` with every failing check's fail lines."""
    bundle, verdict, specs_text, staging = _gate(project, session_id)
    if bundle is None or verdict.failed:
        raise BundleError(verdict.fail_lines())
    return GatedBundle(
        bundle=bundle, specs=settled_entries(specs_text or ""), staging=staging
    )


def _method_changes(
    bundle: Bundle, project: Project, knowledge_root: Path | None
) -> tuple[list[tuple[str, ConfigChange]], Verdict]:
    """The config entries the cited method cards bring, with the verdict on
    reading them. A study citing no method brings none."""
    verdict = Verdict(checker="bundle-methods")
    if not bundle.methods:
        return [], verdict
    if knowledge_root is None or not knowledge_available(knowledge_root):
        verdict.fail(
            "knowledge-unavailable",
            "the knowledge base is unavailable, so the cited methods' config "
            "entries cannot be folded in",
        )
        return [], verdict
    return method_config_changes(bundle, knowledge_root, project.workflow_sha)


# ── fold ─────────────────────────────────────────────────────────────────────


def fold_scenarios(
    iteration_id: int, scenarios: list[Scenario]
) -> dict[str, dict[str, Any]]:
    """The scenarios file's content: each scenario's own changes as a nested
    partial config under its name, last write wins per key, in declaration
    order. A study without scenarios is the one `DEFAULT_SCENARIO` with no
    overrides, so every submission takes the same shape.
    """
    if not scenarios:
        return {DEFAULT_SCENARIO: {}}
    out: dict[str, dict[str, Any]] = {}
    for scenario in scenarios:
        overrides: dict[str, Any] = {}
        for _addr, change in fold_scenario(iteration_id, scenario):
            deep_set(overrides, change.payload.key, change.payload.value)
        out[scenario.name] = overrides
    return out


@dataclass(frozen=True)
class RunPlace:
    """Where a submission executes, as far as its fold cares: the local
    backend, or a cluster with its own facts to start the config from."""

    local: bool = True
    config: dict[str, Any] = field(default_factory=dict)


def fold_base_config(  # noqa: PLR0913, PLR0917 -- the fold's layers are its inputs
    profile: ModelProfile,
    method_changes: list[tuple[str, ConfigChange]],
    common: list[tuple[str, ConfigChange]],
    run_names: list[str],
    scenarios_file: str,
    sharing: SharingDecision,
    staging: Staging,
    reldir: str,
    prefix: str,
    place: RunPlace = RunPlace(),
) -> dict[str, Any]:
    """The submission's base config: the payload fragments (lowest), the
    profile's deployment overlay, the backend's own, the methods' entries,
    the common changes, then what only the harness writes: the `run:` block
    (with the submission's output `prefix`), `custom_rules` pointing at the
    staged rule files and each data change's key pointing at its staged file.
    `reldir` is the submission's workdir-relative dir."""
    cfg: dict[str, Any] = {}
    for layer in staging.layers:
        cfg = deep_merge(cfg, layer)
    cfg = copy.deepcopy(deep_merge(deep_merge(cfg, profile.base_config), place.config))
    for _addr, change in method_changes:
        deep_set(cfg, change.payload.key, change.payload.value)
    for _addr, change in common:
        deep_set(cfg, change.payload.key, change.payload.value)
    cfg["run"] = {
        "name": list(run_names),
        "prefix": prefix,
        "scenarios": {"enable": True, "file": scenarios_file},
        "shared_resources": {
            "policy": sharing.policy,
            "exclude": list(sharing.exclude),
        },
    }
    cfg["custom_rules"] = [f"{reldir}/{p}" for p in staging.rule_files]
    for key, path in staging.data_keys:
        deep_set(cfg, key, f"{reldir}/{path}")
    return cfg


def _dedupe(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(paths))


def _assemble(
    project: Project,
    session_id: uuid.UUID,
    bundle: Bundle,
    knowledge_root: Path | None,
    staging: Staging,
    *,
    index: int,
    place: RunPlace = RunPlace(),
) -> tuple[BundleSubmission | None, Verdict]:
    """Fold a gated bundle into a submission addressed under `index`.

    A `ProfileError` here means a target or verify template names a key
    absent from the effective config, not a bundle-gate failure. Rendered
    targets and verify paths carry the submission's run prefix.
    """
    profile = load_profile(bundle.model)
    method_changes, verdict = _method_changes(bundle, project, knowledge_root)
    if verdict.failed:
        return None, verdict

    common = [(a, c) for a, c in fold(bundle) if isinstance(c, ConfigChange)]
    iteration_id = scenario_iteration_id(bundle)
    declared = list(effective_scenarios(bundle))
    overrides = fold_scenarios(iteration_id, declared)
    scenario_keys = {
        change.payload.key
        for scenario in declared
        for _addr, change in fold_scenario(iteration_id, scenario)
    }
    sharing = sharing_decision(profile, scenario_keys)

    configfile = submission_file_relpath(session_id, index, SUBMISSION_CONFIG)
    scenarios_file = submission_file_relpath(session_id, index, SUBMISSION_SCENARIOS)
    reldir = submission_reldir(session_id, index)
    prefix = submission_prefix(session_id, index)
    config = fold_base_config(
        profile,
        method_changes,
        common,
        list(overrides),
        scenarios_file,
        sharing,
        staging,
        reldir,
        prefix,
        place,
    )
    config_text = yaml.safe_dump(config)
    scenarios_text = yaml.safe_dump(overrides, sort_keys=False)

    cfg = effective_config(project_dir(project), config_text)
    templates = run_targets(profile, bundle.invocation)
    verify_templates = verify_pairs(profile, bundle.invocation)
    specs: list[ScenarioSpec] = []
    for name, own in overrides.items():
        scfg = deep_merge(scenario_config(cfg, name), own)
        specs.append(
            ScenarioSpec(
                name=name,
                overrides=own,
                targets=[
                    prefixed(t, prefix) for t in render_templates(templates, scfg)
                ],
                verify=[
                    (stage, prefixed(rendered, prefix))
                    for stage, template in verify_templates
                    for rendered in render_templates([template], scfg)
                ],
            )
        )
    targets = _dedupe([target for spec in specs for target in spec.targets])
    submission = BundleSubmission(
        bundle=bundle,
        model=bundle.model,
        methods=list(bundle.methods),
        index=index,
        config=config,
        config_text=config_text,
        scenarios=specs,
        scenarios_text=scenarios_text,
        sharing=sharing,
        targets=targets,
        snakemake_args=[
            *(profile.flags if place.local else profile.cluster_flags),
            *targets,
        ],
        configfile=configfile,
        scenarios_file=scenarios_file,
        staging=staging,
    )
    return submission, verdict


def build_submission(
    project: Project,
    session_id: uuid.UUID,
    knowledge_root: Path | None,
    *,
    index: int,
    place: RunPlace = RunPlace(),
) -> BundleSubmission:
    """The submission a gated bundle folds into, addressed under `index`,
    for the backend `place` describes. Raises `BundleError` on any gate or
    fold failure."""
    gated = gate_bundle(project, session_id)
    submission, verdict = _assemble(
        project,
        session_id,
        gated.bundle,
        knowledge_root,
        gated.staging,
        index=index,
        place=place,
    )
    if submission is None:
        raise BundleError(verdict.fail_lines())
    return submission


def preview_submission(
    project: Project, session_id: uuid.UUID, knowledge_root: Path | None
) -> BundlePreview:
    """What the next `submit_bundle` would dispatch, as a verdict plus the
    folded submission when nothing fails. Writes nothing, creates no
    directory: `next_submission_index` is pure path math."""
    bundle, verdict, _specs_text, staging = _gate(project, session_id)
    if bundle is None or verdict.failed:
        return BundlePreview(verdict=verdict, submission=None)
    index = next_submission_index(project, session_id)
    submission, fold_verdict = _assemble(
        project, session_id, bundle, knowledge_root, staging, index=index
    )
    verdict.merge(fold_verdict)
    return BundlePreview(
        verdict=verdict, submission=submission if not verdict.failed else None
    )


# ── submit ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SubmittedBundle:
    """The one run a submission dispatched, with what it will build."""

    run: Run
    submission: BundleSubmission
    # Session-relative.
    manifest_path: str


def _new_manifest(submission: BundleSubmission, bundle_sha: str) -> dict[str, Any]:
    return {
        "version": MANIFEST_VERSION,
        "run_id": None,
        "submission": submission.index,
        "model": submission.model,
        "methods": submission.methods,
        "bundle_sha256": bundle_sha,
        "configfile": submission.configfile,
        "scenarios_file": submission.scenarios_file,
        "run_names": [spec.name for spec in submission.scenarios],
        "shared_resources": {
            "policy": submission.sharing.policy,
            "exclude": list(submission.sharing.exclude),
            "reason": submission.sharing.reason,
            "unshared_keys": list(submission.sharing.unshared_keys),
        },
        "targets": submission.targets,
        "staged": {
            "sha": submission.staging.sha,
            "digest": submission.staging.digest(),
            "files": [
                {
                    "path": f.path,
                    "role": f.role,
                    "sha256": f.sha256,
                    "origin": f.origin,
                }
                for f in submission.staging.files.values()
            ],
        },
        "scenarios": [
            {
                "name": spec.name,
                "verify": [
                    {"stage": stage, "path": path} for stage, path in spec.verify
                ],
                "verdict": None,
                "findings": [],
                "network_path": None,
            }
            for spec in submission.scenarios
        ],
        "created": datetime.now(UTC).isoformat(),
        "verdict": None,
        "findings": [],
        "failed_scenarios": [],
        "settled_at": None,
    }


def _manifest_path(project: Project, session_id: uuid.UUID, submission: int) -> Path:
    return (
        session_dir(project, session_id)
        / SESSION_RUNS_DIR
        / str(submission)
        / MANIFEST_NAME
    )


def _write_manifest(
    project: Project, session_id: uuid.UUID, submission: int, manifest: dict[str, Any]
) -> None:
    _manifest_path(project, session_id, submission).write_text(
        json.dumps(manifest, indent=2)
    )


@dataclass(frozen=True)
class StagedBundle:
    """A submission materialized in its own dir, not yet dispatched."""

    submission: BundleSubmission
    bundle_sha: str
    # Session-relative.
    manifest_path: str


def _resolve_place(
    db: Session,
    *,
    user: User,
    project: Project,
    registry: BackendRegistry,
    backend_id: uuid.UUID | None,
    backend_name: str | None,
) -> tuple[ComputeBackendRow, str, RunPlace]:
    """The backend and workflow a submission runs on, and the fold's place."""
    backend, workflow = resolve_run_target(
        db,
        user=user,
        project=project,
        backend_id=backend_id,
        backend_name=backend_name,
        registry=registry,
    )
    place = RunPlace(
        local=is_local_backend(backend),
        config=registry.require_backend(backend.id).study_config,
    )
    return backend, workflow, place


def _materialize(
    project: Project,
    session_id: uuid.UUID,
    index: int,
    place: RunPlace,
    manifest: dict[str, Any] | None = None,
) -> StagedBundle:
    """Gate the bundle, fold it under `index`, and write the submission's
    config, scenarios file, staged files and manifest. With `manifest`, the
    submission was staged before: the bundle must still hash the same, and
    that manifest is kept."""
    submission = build_submission(
        project, session_id, settings.knowledge_path, index=index, place=place
    )
    bundle_text = read_session_artifact(project, session_id, "bundle.yaml")
    bundle_sha = hashlib.sha256(bundle_text.encode()).hexdigest()
    if manifest is not None and manifest.get("bundle_sha256") != bundle_sha:
        msg = (
            f"stale-submission: bundle.yaml changed since submission {index} was "
            "staged; stage it again"
        )
        raise BundleError(msg)

    run_dir = submission_dir(project, session_id, index)
    run_dir.joinpath(SUBMISSION_CONFIG).write_text(submission.config_text)
    run_dir.joinpath(SUBMISSION_SCENARIOS).write_text(submission.scenarios_text)
    for staged in submission.staging.files.values():
        write_submission_file(project, session_id, index, staged.path, staged.content)
    if manifest is None:
        _write_manifest(
            project, session_id, index, _new_manifest(submission, bundle_sha)
        )
    return StagedBundle(
        submission=submission,
        bundle_sha=bundle_sha,
        manifest_path=manifest_relpath(index),
    )


def stage_bundle(
    db: Session,
    *,
    access: Access,
    session: AgentSession,
    registry: BackendRegistry,
    backend_id: uuid.UUID | None = None,
    backend_name: str | None = None,
) -> StagedBundle:
    """Gate the session's bundle and materialize the next submission in its
    own dir without dispatching it, so the agent can dry-run the fold first.
    `dispatch_staged` runs it; a bundle edited in between is refused there."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    _backend, _workflow, place = _resolve_place(
        db,
        user=access.user,
        project=project,
        registry=registry,
        backend_id=backend_id,
        backend_name=backend_name,
    )
    index = next_submission_index(project, session.id)
    return _materialize(project, session.id, index, place)


async def dispatch_staged(
    db: Session,
    *,
    access: Access,
    session: AgentSession,
    registry: BackendRegistry,
    submission: int,
    backend_id: uuid.UUID | None = None,
    backend_name: str | None = None,
) -> SubmittedBundle:
    """Dispatch a submission `stage_bundle` materialized, as its one run.

    The bundle is gated and folded again under the same index, so the files
    the run reads are the gate's own and a bundle.yaml edited since staging
    is refused (`stale-submission`); a submission already dispatched is
    refused too. The backend and workflow resolve like every other run
    (`resolve_run_target`: a registered project runs in place, a provisioned
    one runs its cloned workflow), and the fold starts from that backend's
    own config and flags. The checkout is never written, so a registered
    project submits like any other and a submission made while another run
    is live waits QUEUED on the project's run lease. The files land before
    the dispatch: pypsa-eur reads a missing scenarios file as "no scenarios"
    without complaint, so a run row must never exist ahead of its files.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    try:
        manifest = read_manifest(project, session.id, submission)
    except OSError as exc:
        msg = f"submission {submission} was never staged; call stage first"
        raise BundleError(msg) from exc
    if manifest.get("run_id") is not None:
        msg = (
            f"submission {submission} was already dispatched as run "
            f"{manifest['run_id']}"
        )
        raise BundleError(msg)
    backend, workflow, place = _resolve_place(
        db,
        user=access.user,
        project=project,
        registry=registry,
        backend_id=backend_id,
        backend_name=backend_name,
    )
    staged = _materialize(project, session.id, submission, place, manifest)
    folded = staged.submission

    params = RunCreateParams(
        workflow=workflow,
        configfile=folded.configfile,
        snakemake_args=folded.snakemake_args,
        # Composed by the model profile, not a client: reserved flags
        # (--workflow-profile none) are the app's own here.
        trusted_args=True,
        # The settlement reads every scenario's verify paths on the hub, and
        # the prepared network lives outside the declared pull.
        pull_extra=tuple(
            _dedupe(
                [
                    f"/{escape_pattern(path)}"
                    for spec in folded.scenarios
                    for _, path in spec.verify
                ]
            )
        ),
        agent_session_id=session.id,
        kind="bundle",
    )
    try:
        run = await dispatch_run(db, access=access, backend=backend, params=params)
    except DomainError as exc:
        msg = f"the submission could not be dispatched: {exc.detail}"
        raise BundleError(msg) from exc

    manifest["run_id"] = str(run.id)
    _write_manifest(project, session.id, submission, manifest)
    _carry_over(db, project, session, run)
    return SubmittedBundle(
        run=run, submission=folded, manifest_path=staged.manifest_path
    )


def _carry_over(db: Session, project: Project, session: AgentSession, run: Run) -> None:
    """The planned run's Inputs board moves under the run; a failure there
    never fails the dispatch (lkslab/pypsa-app#496)."""
    # planned_run reads this module's bundle runs: imported here, not above.
    from pypsa_app.backend.services.agent.planned_run import (  # noqa: PLC0415
        carry_over,
    )

    try:
        carry_over(db, project, session.id, run)
    except Exception:
        db.rollback()
        logger.warning(
            "the planned run's board did not move to run %s", run.id, exc_info=True
        )


async def submit_bundle(
    db: Session,
    *,
    access: Access,
    session: AgentSession,
    registry: BackendRegistry,
    backend_id: uuid.UUID | None = None,
    backend_name: str | None = None,
    submission: int | None = None,
) -> SubmittedBundle:
    """Stage and dispatch the session's bundle in one step, or, with
    `submission`, dispatch one `stage_bundle` materialized (the agent's
    path: stage, dry-run, submit)."""
    if submission is None:
        submission = stage_bundle(
            db,
            access=access,
            session=session,
            registry=registry,
            backend_id=backend_id,
            backend_name=backend_name,
        ).submission.index
    return await dispatch_staged(
        db,
        access=access,
        session=session,
        registry=registry,
        submission=submission,
        backend_id=backend_id,
        backend_name=backend_name,
    )


def read_manifest(
    project: Project, session_id: uuid.UUID, submission: int
) -> dict[str, Any]:
    """A submission's manifest, read back from where `submit_bundle` wrote it."""
    manifest: dict[str, Any] = json.loads(
        _manifest_path(project, session_id, submission).read_text()
    )
    return manifest


def manifest_relpath(submission: int) -> str:
    """A submission's manifest path, relative to its session dir."""
    return f"{SESSION_RUNS_DIR}/{submission}/{MANIFEST_NAME}"


# ── submissions in the database ──────────────────────────────────────────────


def session_bundle_runs(db: Session, session_id: uuid.UUID) -> list[Run]:
    """Every bundle run a session dispatched, oldest first."""
    return list(
        db.scalars(
            select(Run)
            .where(Run.agent_session_id == session_id, Run.kind == "bundle")
            .order_by(Run.created_at.asc())
        )
    )


def submission_runs(db: Session, session_id: uuid.UUID, submission: int) -> list[Run]:
    """The runs dispatched under one submission index, oldest first: one,
    unless a submission was dispatched twice."""
    return [
        run
        for run in session_bundle_runs(db, session_id)
        if (key := bundle_run_key(run.configfile or "")) is not None
        and key.submission == submission
    ]


def latest_settled_submission(db: Session, session_id: uuid.UUID) -> int | None:
    """The newest submission whose run reached a terminal status, pass or
    fail, or None when no submission has settled yet.

    A submission still running does not count, and neither does it hide an
    earlier settled one: the study's oracle is the newest complete set.
    """
    by_submission: dict[int, list[Run]] = {}
    for run in session_bundle_runs(db, session_id):
        key = bundle_run_key(run.configfile or "")
        if key is not None:
            by_submission.setdefault(key.submission, []).append(run)
    for submission in sorted(by_submission, reverse=True):
        if all(run.status in TERMINAL_STATUSES for run in by_submission[submission]):
            return submission
    return None


def oracle_run_ids(db: Session, session_id: uuid.UUID) -> list[str]:
    """The run ids of the newest settled submission, one in the normal case;
    empty when none has settled. The strings a Results figure's source must
    cite."""
    submission = latest_settled_submission(db, session_id)
    if submission is None:
        return []
    return [str(run.id) for run in submission_runs(db, session_id, submission)]


# ── settlement ───────────────────────────────────────────────────────────────


def _one_fail(code: str, msg: str) -> Verdict:
    verdict = Verdict(checker="bundle-settlement")
    verdict.fail(code, msg)
    return verdict


_NETWORK_STAGES: tuple[NetworkStage, ...] = ("solved", "prepared")

_VERDICT_PREFIX = "Bundle verdict: "


def bundle_verdict(text: str) -> BundleVerdict | None:
    """The verdict named by the header line of a `_verdict_block`, else None."""
    first = text.split("\n", 1)[0]
    value = first.removeprefix(_VERDICT_PREFIX).split(" (", 1)[0]
    if first.startswith(_VERDICT_PREFIX) and value in get_args(BundleVerdict):
        return cast("BundleVerdict", value)
    return None


@dataclass(frozen=True)
class ScenarioResult:
    """One scenario's post-run standing: its verdict, the network it
    produced, the findings behind the verdict."""

    name: str
    verdict: BundleVerdict | None
    network_path: str | None
    findings: list[Finding]
    # The stage of the picked network, `solved` or `prepared`; None without one.
    network_stage: NetworkStage | None = None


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


def _scenario_entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    entries = manifest.get("scenarios") or []
    return [entry for entry in entries if isinstance(entry, dict)]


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


def _settle_scenario(
    bundle: Bundle,
    project: Project,
    workdir: Path,
    entry: dict[str, Any],
    extraction_dir: Path,
    reference: tuple[NetworkStage, str] | None,
    knowledge_model: Model | None,
) -> ScenarioResult:
    """Post-run checks for one scenario: cited asserts against the picked
    network, the scenario's own effects against the reference's network
    (`reference` None for the reference itself: its cap check alone), plus
    extraction when declared and exec is active."""
    name = str(entry.get("name") or DEFAULT_SCENARIO)
    checks, picked = _pick_network(workdir, entry.get("verify") or [])
    network_path: str | None = None
    network_stage: NetworkStage | None = None
    if picked is not None:
        stage, relpath = picked
        network_path = relpath
        network_stage = stage
        network = workdir / relpath
        record = _current_record(project, workdir, relpath)
        checks.merge(
            check_network_asserts(
                bundle, record, stage, settings.knowledge_path, knowledge_model
            )
        )
        checks.merge(
            check_scenario_effects(
                bundle,
                name,
                network,
                stage,
                reference_path=workdir / reference[1] if reference else None,
                reference_stage=reference[0] if reference else None,
            )
        )
        if _extraction_declared(bundle):
            if settings.exec_active:
                checks.merge(
                    run_extraction(bundle, workdir, network, extraction_dir / name)
                )
            else:
                checks.skip(
                    "extraction-disabled",
                    "extraction scripts do not run in this deployment",
                )
    return ScenarioResult(
        name=name,
        verdict="fail" if checks.failed else "pass",
        network_path=network_path,
        findings=list(checks.findings),
        network_stage=network_stage,
    )


def _failed_scenarios(run: Run) -> list[str]:
    """The scenario the run's earliest failed job belonged to, read off its
    `{run}` wildcard; empty when no job failed or the job carried none."""
    job = failed_job_of(run)
    if job is None or not isinstance(job.wildcards, dict):
        return []
    name = job.wildcards.get("run")
    return [str(name)] if name else []


def _settle_scenarios(
    project: Project, session_id: uuid.UUID, submission: int, manifest: dict[str, Any]
) -> tuple[Verdict, list[ScenarioResult]]:
    """Every scenario's post-run checks, and the submission-level verdict
    that merges them, each finding prefixed with its scenario."""
    bundle_text = read_session_artifact(project, session_id, "bundle.yaml")
    bundle, _parse_verdict = check_bundle(bundle_text)
    if bundle is None:
        return _one_fail("bundle-unparseable", "bundle.yaml no longer parses"), []

    workdir = project_dir(project)
    extraction_dir = submission_dir(project, session_id, submission) / "extraction"
    profile = profile_for_url(project.workflow_url)
    knowledge_model = profile.knowledge_model if profile else None
    # The first scenario is the reference every other one is held against.
    results: list[ScenarioResult] = []
    reference: tuple[NetworkStage, str] | None = None
    for index, entry in enumerate(_scenario_entries(manifest)):
        result = _settle_scenario(
            bundle, project, workdir, entry, extraction_dir, reference, knowledge_model
        )
        if index == 0 and result.network_stage and result.network_path:
            reference = (result.network_stage, result.network_path)
        results.append(result)
    checks = Verdict(checker="bundle-settlement")
    for result in results:
        for finding in result.findings:
            checks.findings.append(
                Finding(
                    level=finding.level,
                    code=finding.code,
                    msg=f"{result.name}: {finding.msg}",
                )
            )
    return checks, results


@dataclass(frozen=True)
class Settlement:
    """A settled submission: its verdict, the findings behind it, every
    scenario's result and the scenarios the workflow itself reported failed."""

    verdict: BundleVerdict
    checks: Verdict
    results: list[ScenarioResult]
    failed_scenarios: list[str]
    # The deciding job's cause when an outage, not the study, failed the run.
    cause: str | None = None


def _settle(
    run: Run,
    project: Project,
    session_id: uuid.UUID,
    submission: int,
    manifest: dict[str, Any],
) -> Settlement:
    failed_scenarios = _failed_scenarios(run)
    if run.status in _CRASHED:
        return Settlement(
            "infra-error", Verdict(checker="bundle-settlement"), [], failed_scenarios
        )
    checks, results = _settle_scenarios(project, session_id, submission, manifest)
    for name in failed_scenarios:
        job = failed_job_of(run)
        rule = f" in rule {job.rule}" if job is not None else ""
        checks.fail("scenario-failed", f"scenario '{name}' failed{rule}")
    if run.status == RunStatus.FAILED:
        failed, code, cause = _failed_run_verdict(run)
        if code is not None and cause is not None:
            checks.warn(code, cause)
        return Settlement(failed, checks, results, failed_scenarios, cause)
    verdict: BundleVerdict = "fail" if checks.failed else "pass"
    return Settlement(verdict, checks, results, failed_scenarios)


def _write_settlement(
    project: Project,
    session_id: uuid.UUID,
    submission: int,
    manifest: dict[str, Any],
    settlement: Settlement,
) -> None:
    by_name = {result.name: result for result in settlement.results}
    for entry in _scenario_entries(manifest):
        result = by_name.get(str(entry.get("name")))
        if result is None:
            continue
        entry["verdict"] = result.verdict
        entry["findings"] = [finding.model_dump() for finding in result.findings]
        entry["network_path"] = result.network_path
        entry["network_stage"] = result.network_stage
    manifest["verdict"] = settlement.verdict
    manifest["findings"] = [f.model_dump() for f in settlement.checks.findings]
    manifest["failed_scenarios"] = settlement.failed_scenarios
    manifest["settled_at"] = datetime.now(UTC).isoformat()
    _write_manifest(project, session_id, submission, manifest)


def _scenarios_line(results: list[ScenarioResult]) -> str:
    parts = []
    for result in results:
        detail = ""
        if result.verdict == "pass" and result.network_path:
            detail = f" ({result.network_path})"
        elif result.verdict == "fail":
            codes = [f.code for f in result.findings if f.level == "fail"]
            detail = f" ({codes[0]})" if codes else ""
        parts.append(f"{result.name} {result.verdict or 'unchecked'}{detail}")
    return "Scenarios: " + "; ".join(parts)


def _verdict_block(
    verdict: BundleVerdict,
    checks: Verdict | None,
    submission: int | None,
    results: list[ScenarioResult],
    failed_scenarios: list[str] | None = None,
    cause: str | None = None,
) -> str:
    head = f"{_VERDICT_PREFIX}{verdict}"
    if submission is not None:
        head += f" (submission {submission})"
    lines = [head]
    if cause:
        lines.append(f"Cause: {cause}")
    elif verdict != "pass" and checks is not None and checks.findings:
        lines.append(checks.fail_lines())
    if results:
        lines.append(_scenarios_line(results))
    # A scenario that changed nothing the solver saw, or a cap that did not
    # bind, is a result in its own right: relayed on a pass too.
    if checks is not None:
        lines.extend(
            f"[WARN] {f.code}: {f.msg}"
            for f in checks.findings
            if f.level == "warn" and f.code in RELAYED_WARN_CODES
        )
    if failed_scenarios:
        label = "Failed scenario" if len(failed_scenarios) == 1 else "Failed scenarios"
        lines.append(f"{label}: {', '.join(failed_scenarios)}")
    if submission is not None:
        lines.append(f"Manifest: {manifest_relpath(submission)} (session artifact)")
    return "\n".join(lines)


def _resolve_manifest(
    db: Session, run: Run, submission: int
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
        manifest = read_manifest(project, session_id, submission)
    except Exception:
        logger.warning(
            "Manifest read failed for run %s (submission %s)",
            run.id,
            submission,
            exc_info=True,
        )
        return _one_fail(
            "manifest-unreadable",
            f"manifest unreadable: {manifest_relpath(submission)}",
        )
    return project, session_id, manifest


@dataclass(frozen=True)
class SettledBundleRun:
    """What settling a bundle run produced: the resume text block, and the
    settlement behind it when the run resolved to one (None on the
    infra-error paths where no manifest or project could be read)."""

    text: str
    settlement: Settlement | None


def _settle_resolved(
    run: Run,
    project: Project,
    session_id: uuid.UUID,
    submission: int,
    manifest: dict[str, Any],
) -> SettledBundleRun:
    """Determine the verdicts, rewrite the manifest, and render the text
    block, once the run's project/session/manifest are all in hand."""
    try:
        settlement = _settle(run, project, session_id, submission, manifest)
    except Exception:  # a checker bug must not break the resume
        logger.warning(
            "Bundle settlement checks failed for run %s", run.id, exc_info=True
        )
        settlement = Settlement(
            "infra-error",
            _one_fail(
                "settlement-error", "internal error while running post-run checks"
            ),
            [],
            [],
        )

    try:
        _write_settlement(project, session_id, submission, manifest, settlement)
    except Exception:  # the verdict still reaches the chat
        logger.warning("Manifest rewrite failed for run %s", run.id, exc_info=True)

    text = _verdict_block(
        settlement.verdict,
        settlement.checks,
        submission,
        settlement.results,
        settlement.failed_scenarios,
        settlement.cause,
    )
    return SettledBundleRun(text, settlement)


@dataclass(frozen=True)
class BundleRunSubmission:
    """A bundle run's submission as the analyst and the diagnostician read
    it: the model, the files, the sharing decision and every scenario with
    the network it produced."""

    submission: int
    model: str
    configfile: str
    scenarios_file: str | None
    shared_resources: dict[str, Any]
    verdict: str | None
    failed_scenarios: list[str]
    scenarios: list[ScenarioResult]
    # Path, role and origin per staged file.
    staged_files: list[dict[str, str]]


def _manifest_scenarios(
    project: Project, manifest: dict[str, Any]
) -> list[ScenarioResult]:
    """Every scenario of a manifest with its recorded verdict and findings
    and the network that exists on disk right now."""
    workdir = project_dir(project)
    results: list[ScenarioResult] = []
    for entry in _scenario_entries(manifest):
        _checks, picked = _pick_network(workdir, entry.get("verify") or [])
        verdict = entry.get("verdict")
        results.append(
            ScenarioResult(
                name=str(entry.get("name") or DEFAULT_SCENARIO),
                verdict=verdict if verdict in ("pass", "fail", "infra-error") else None,
                network_path=picked[1] if picked is not None else None,
                network_stage=picked[0] if picked is not None else None,
                findings=[
                    Finding.model_validate(f)
                    for f in entry.get("findings") or []
                    if isinstance(f, dict)
                ],
            )
        )
    return results


def scenario_solved_paths(db: Session, run: Run) -> dict[str, list[str]]:
    """Each scenario's `solved` verify paths (workdir-relative, in the order
    its manifest entry declares them), keyed by scenario name. Two paths with
    one file name are one network twice over (a bundle's own verify networks
    lead the profile's, so a method's variant `solved.nc` comes before the
    base solve it builds on): the first is kept, the rest left out. Scenarios
    without one are left out; empty for any run that is not a bundle run or
    whose manifest cannot be read."""
    if run.kind != "bundle" or run.configfile is None:
        return {}
    key = bundle_run_key(run.configfile)
    if key is None:
        return {}
    resolved = _resolve_manifest(db, run, key.submission)
    if isinstance(resolved, Verdict):
        return {}
    _project, _session_id, manifest = resolved
    solved: dict[str, list[str]] = {}
    for entry in _scenario_entries(manifest):
        name = str(entry.get("name") or DEFAULT_SCENARIO)
        by_stem: dict[str, str] = {}
        for v in entry.get("verify") or []:
            if not isinstance(v, dict) or v.get("stage") != "solved":
                continue
            path = str(v.get("path") or "")
            if path:
                by_stem.setdefault(PurePosixPath(path).stem, path)
        if by_stem and name not in solved:
            solved[name] = list(by_stem.values())
    return solved


def scenario_network_names(db: Session, run: Run) -> dict[str, str]:
    """The name of each solved network a run's scenarios declare, keyed by
    its workdir path. A scenario with one solved path lends it its own name
    (a study's variants read as its scenarios wherever the app names them);
    a scenario with several (a pathway's horizons) names each after its file
    (`solved_2030`), or `<scenario> <year>` when the run has other scenarios
    too, so two scenarios' horizons never share a name. A path two scenarios
    declare keeps the first scenario's name.

    The conversion stamps those records with these names, which makes each of
    them a scenario network of the run (`NetworkEntry.role`).
    """
    solved = scenario_solved_paths(db, run)
    names: dict[str, str] = {}
    for name, paths in solved.items():
        for path in paths:
            if path in names:
                continue
            names[path] = (
                name if len(paths) == 1 else _horizon_name(name, path, len(solved))
            )
    return names


_HORIZON_YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")


def _horizon_name(scenario: str, path: str, scenarios: int) -> str:
    """What one horizon of a pathway is called: its file's stem when the run
    has the one scenario, else the scenario and the year the stem names (the
    stem itself when it names none)."""
    stem = PurePosixPath(path).stem
    if scenarios == 1:
        return stem
    years = _HORIZON_YEAR.findall(stem)
    return f"{scenario} {years[-1]}" if years else f"{scenario} {stem}"


def bundle_run_submission(db: Session, run: Run) -> BundleRunSubmission | None:
    """The submission a bundle run executes, from its manifest, or None when
    the run is not a bundle run or its manifest cannot be read."""
    if run.kind != "bundle" or run.configfile is None:
        return None
    key = bundle_run_key(run.configfile)
    if key is None:
        return None
    resolved = _resolve_manifest(db, run, key.submission)
    if isinstance(resolved, Verdict):
        return None
    project, _session_id, manifest = resolved
    shared = manifest.get("shared_resources")
    verdict = manifest.get("verdict")
    staged = manifest.get("staged") or {}
    staged_files = [
        {
            "path": str(f.get("path", "")),
            "role": str(f.get("role", "")),
            "origin": str(f.get("origin", "")),
        }
        for f in (staged.get("files") or [] if isinstance(staged, dict) else [])
        if isinstance(f, dict)
    ]
    return BundleRunSubmission(
        submission=key.submission,
        model=str(manifest.get("model", "pypsa-eur")),
        configfile=run.configfile,
        scenarios_file=manifest.get("scenarios_file"),
        shared_resources=dict(shared) if isinstance(shared, dict) else {},
        verdict=str(verdict) if verdict else None,
        failed_scenarios=[str(n) for n in manifest.get("failed_scenarios") or []],
        scenarios=_manifest_scenarios(project, manifest),
        staged_files=staged_files,
    )


def settle_bundle_run(db: Session, run: Run) -> SettledBundleRun:
    """Post-run settlement for a bundle run: per-scenario checks, manifest
    rewrite, and the resume text block reporting the submission's verdict
    with every scenario's own, plus the settlement itself for the handover
    (`services/agent/handover.py`) to read.

    Genuinely total. Any internal error anywhere in the settlement settles
    as "infra-error" with a one-line reason instead of raising, so a
    settlement bug never breaks the resume sweep; those paths carry no
    settlement.
    """
    key = bundle_run_key(run.configfile or "")
    submission = key.submission if key is not None else None
    try:
        if submission is None:
            text = _verdict_block(
                "infra-error",
                _one_fail(
                    "bundle-run-unlinked", "run's configfile is not a bundle run"
                ),
                None,
                [],
            )
            return SettledBundleRun(text, None)

        resolved = _resolve_manifest(db, run, submission)
        if isinstance(resolved, Verdict):
            text = _verdict_block("infra-error", resolved, submission, [])
            return SettledBundleRun(text, None)
        project, session_id, manifest = resolved

        return _settle_resolved(run, project, session_id, submission, manifest)
    except Exception:  # the whole settlement body is guarded
        logger.warning("Bundle settlement crashed for run %s", run.id, exc_info=True)
        text = _verdict_block(
            "infra-error",
            _one_fail(
                "settlement-error", "internal error while settling the bundle run"
            ),
            submission,
            [],
        )
        return SettledBundleRun(text, None)


__all__ = [
    "MANIFEST_NAME",
    "MANIFEST_VERSION",
    "BundleError",
    "BundlePreview",
    "BundleRunKey",
    "BundleRunSubmission",
    "BundleSubmission",
    "BundleVerdict",
    "ScenarioResult",
    "ScenarioSpec",
    "SettledBundleRun",
    "Settlement",
    "SubmittedBundle",
    "build_submission",
    "bundle_run_key",
    "bundle_run_submission",
    "bundle_verdict",
    "fold_base_config",
    "fold_scenarios",
    "gate_bundle",
    "latest_settled_submission",
    "manifest_relpath",
    "oracle_run_ids",
    "preview_submission",
    "read_manifest",
    "scenario_network_names",
    "session_bundle_runs",
    "settle_bundle_run",
    "stage_for",
    "submission_runs",
    "submit_bundle",
]
