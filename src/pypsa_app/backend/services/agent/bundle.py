"""Turning a verified bundle into the study's runs, one per scenario.

`submit_bundle` gates a session's `bundle.yaml` against every static check
the harness can run before dispatch (structure, config-static with the
cited method cards' entries folded in, the frame against the tracker,
extraction-static, the pre-bundle tracker gate; report.md is the report
writer's, never a gate), folds it into one config overlay per scenario on
top of the checkout's own `config.default.yaml`, and dispatches each as a
`kind="bundle"` run through the same pipeline every other run executes
through. The fold is deterministic from the artifacts: the model profile's
deployment overlay, then the cited methods' config entries, then the
bundle's common changes, then the scenario's own, with `run.name` set to
the scenario. `gate_bundle`, `fold_config` and `build_run_specs` are pure
over the artifacts so the fold can be exercised without a database.

Sibling runs of one submission execute sequentially under the default
`run_concurrency` of 1; a higher setting would let them share one
checkout's `.snakemake` lock, which this module does not arbitrate.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import yaml
from sqlalchemy import select

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, Run, RunStatus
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
from pypsa_app.backend.referee.tracker import check_tracker, settled_entries
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.agent.artifacts import peek_artifact, read_artifact
from pypsa_app.backend.services.agent.model_profile import (
    ModelProfile,
    deep_set,
    effective_config,
    load_profile,
    render_templates,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.services.backend_registry import is_local_backend
from pypsa_app.backend.services.project_workdir import (
    SESSION_RUNS_DIR,
    next_submission_index,
    project_dir,
    scenario_run_dir,
    scenario_run_reldir,
    session_dir,
    submission_dir,
)
from pypsa_app.backend.services.run_dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings
from snakedispatch.control import APP_DIR

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, User
    from pypsa_app.backend.referee.bundle import ModelName

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
SUBMISSION_NAME = "submission.json"
BundleVerdict = Literal["pass", "fail", "infra-error"]

# Terminal statuses that settle without post-run checks. The run never
# produced artifacts to check, and the resume's existing log tail already
# carries the failure detail.
_NO_CHECKS_VERDICT: dict[RunStatus, BundleVerdict] = {
    RunStatus.FAILED: "fail",
    RunStatus.CRASHED: "infra-error",
}

_BUNDLE_CONFIGFILE_RE = re.compile(
    rf"{re.escape(APP_DIR)}/sessions/[^/]+/{re.escape(SESSION_RUNS_DIR)}"
    r"/(\d+)/([a-z0-9-]+)/config\.yaml"
)


class BundleError(DomainError):
    """A bundle could not be submitted. Client-facing, so the message is
    fail lines or a plain sentence, never a filesystem path."""

    status_code = 422


@dataclass(frozen=True)
class BundleRunKey:
    """Which submission and scenario a bundle run belongs to, as its
    configfile path encodes it."""

    submission: int
    scenario: str


def bundle_run_key(configfile: str) -> BundleRunKey | None:
    """The submission and scenario a bundle run's configfile encodes, `None`
    on any other shape."""
    match = _BUNDLE_CONFIGFILE_RE.fullmatch(configfile)
    if match is None:
        return None
    return BundleRunKey(submission=int(match.group(1)), scenario=match.group(2))


@dataclass(frozen=True)
class GatedBundle:
    """A bundle that passed every static gate, with the tracker it agrees with."""

    bundle: Bundle
    tracker: dict[str, Any]


@dataclass(frozen=True)
class ScenarioRunSpec:
    """Everything one scenario's run needs to dispatch, already rendered."""

    scenario: str
    config_text: str
    targets: list[str]
    verify: list[tuple[str, str]]
    # The profile's flags plus the targets, what the run hands snakemake.
    snakemake_args: list[str]


@dataclass(frozen=True)
class BundleSubmission:
    """A gated bundle folded into one run spec per scenario."""

    bundle: Bundle
    model: ModelName
    methods: list[str]
    specs: list[ScenarioRunSpec]


def _extraction_declared(bundle: Bundle) -> bool:
    """Whether the newest iteration declares extraction, `check_extraction_static`'s
    own scope. An earlier, already-superseded iteration's extraction never runs."""
    newest = max(bundle.iterations, key=lambda iteration: iteration.id)
    return bool(newest.extraction)


def gate_bundle(project: Project, session_id: uuid.UUID) -> GatedBundle:
    """Every static check a bundle must pass before it can be submitted.

    Raises `BundleError` joining every failing check's fail lines. Nothing is
    written or dispatched here. report.md is not gated: the interview settles
    a study in tracker.yaml alone, the report is written on request.
    """
    sdir = session_dir(project, session_id)
    text = read_artifact(project, session_id, "bundle.yaml")
    tracker_text = peek_artifact(project, session_id, "tracker.yaml")

    bundle, verdict = check_bundle_static(
        text,
        tracker_text,
        project_dir(project),
        settings.knowledge_path,
        project.workflow_sha,
    )
    if bundle is None:
        raise BundleError(verdict.fail_lines())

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

    verdict.merge(check_tracker(sdir, "pre-bundle"))

    if verdict.failed:
        raise BundleError(verdict.fail_lines())

    return GatedBundle(bundle=bundle, tracker=settled_entries(tracker_text or ""))


def fold_config(
    profile: ModelProfile,
    method_changes: list[tuple[str, ConfigChange]],
    common: list[tuple[str, ConfigChange]],
    scenario: Scenario | None,
    iteration_id: int,
) -> dict[str, Any]:
    """One scenario's config overlay: the profile's deployment overlay, then
    the methods' entries, then the common changes, then the scenario's own,
    with `run.name` set to the scenario (or `DEFAULT_SCENARIO`)."""
    overlay = copy.deepcopy(profile.base_config)
    for _addr, change in method_changes:
        deep_set(overlay, change.payload.key, change.payload.value)
    for _addr, change in common:
        deep_set(overlay, change.payload.key, change.payload.value)
    if scenario is not None:
        for _addr, change in fold_scenario(iteration_id, scenario):
            deep_set(overlay, change.payload.key, change.payload.value)
    deep_set(overlay, "run.name", scenario.name if scenario else DEFAULT_SCENARIO)
    return overlay


def build_run_specs(
    project: Project, session_id: uuid.UUID, knowledge_root: Path | None
) -> BundleSubmission:
    """The bundle's run specs, one per scenario: folded config, rendered
    targets, verify pairs.

    Runs `gate_bundle` first. A `ProfileError` past the gate means a target
    or verify template names a key absent from the effective config, not a
    bundle-gate failure.
    """
    gated = gate_bundle(project, session_id)
    bundle = gated.bundle
    profile = load_profile(bundle.model)

    method_changes: list[tuple[str, ConfigChange]] = []
    if bundle.methods:
        if knowledge_root is None or not knowledge_available(knowledge_root):
            msg = (
                "the knowledge base is unavailable, so the cited methods' "
                "config entries cannot be folded in"
            )
            raise BundleError(msg)
        method_changes, method_verdict = method_config_changes(
            bundle, knowledge_root, project.workflow_sha
        )
        if method_verdict.failed:
            raise BundleError(method_verdict.fail_lines())

    common = [(a, c) for a, c in fold(bundle) if isinstance(c, ConfigChange)]
    iteration_id = scenario_iteration_id(bundle)
    scenarios: list[Scenario | None] = list(effective_scenarios(bundle)) or [None]

    specs: list[ScenarioRunSpec] = []
    for scenario in scenarios:
        overlay = fold_config(profile, method_changes, common, scenario, iteration_id)
        config_text = yaml.safe_dump(overlay)
        cfg = effective_config(project_dir(project), config_text)
        targets = render_templates(run_targets(profile, bundle.invocation), cfg)
        verify = [
            (stage, rendered)
            for stage, template in verify_pairs(profile, bundle.invocation)
            for rendered in render_templates([template], cfg)
        ]
        specs.append(
            ScenarioRunSpec(
                scenario=str(overlay["run"]["name"]),
                config_text=config_text,
                targets=targets,
                verify=verify,
                snakemake_args=[*profile.flags, *targets],
            )
        )
    return BundleSubmission(
        bundle=bundle, model=bundle.model, methods=list(bundle.methods), specs=specs
    )


async def submit_bundle(
    db: Session,
    *,
    user: User,
    session: AgentSession,
    project: Project,
    backend_id: uuid.UUID | None = None,
) -> tuple[list[Run], int]:
    """Gate the session's bundle, materialize one run per scenario, and
    dispatch them.

    The backend and workflow resolve like every other run
    (`resolve_run_target`: a registered project runs in place, a provisioned
    one runs its pinned workflow), then the local-backend restriction bundle
    runs carry applies. A dispatch failure mid-set leaves the runs already
    dispatched real; the error names the scenario that did not start.
    """
    backend, workflow = resolve_run_target(
        db, user=user, project=project, backend_id=backend_id, extra_files=None
    )
    if not is_local_backend(backend):
        msg = "Bundle runs execute on the local backend only"
        raise BundleError(msg)

    submission = build_run_specs(project, session.id, settings.knowledge_path)
    index = next_submission_index(project, session.id)
    bundle_text = read_artifact(project, session.id, "bundle.yaml")
    bundle_sha = hashlib.sha256(bundle_text.encode()).hexdigest()
    scenario_names = [spec.scenario for spec in submission.specs]

    runs: list[Run] = []
    for spec in submission.specs:
        run_dir = scenario_run_dir(project, session.id, index, spec.scenario)
        run_dir.joinpath("config.yaml").write_text(spec.config_text)
        configfile = (
            f"{scenario_run_reldir(session.id, index, spec.scenario)}/config.yaml"
        )

        params = RunCreateParams(
            workflow=workflow,
            configfile=configfile,
            snakemake_args=spec.snakemake_args,
            agent_session_id=session.id,
            kind="bundle",
        )
        try:
            run = await dispatch_run(
                db, user=user, project=project, backend=backend, params=params
            )
        except DomainError as exc:
            msg = f"scenario '{spec.scenario}' could not be dispatched: {exc.detail}"
            raise BundleError(msg) from exc

        manifest = {
            "version": 2,
            "run_id": str(run.id),
            "submission": index,
            "scenario": spec.scenario,
            "scenarios": scenario_names,
            "model": submission.model,
            "methods": submission.methods,
            "bundle_sha256": bundle_sha,
            "configfile": configfile,
            "targets": spec.targets,
            "verify": [{"stage": stage, "path": path} for stage, path in spec.verify],
            "created": datetime.now(UTC).isoformat(),
        }
        run_dir.joinpath(MANIFEST_NAME).write_text(json.dumps(manifest, indent=2))
        runs.append(run)

    record = {
        "version": 1,
        "submission": index,
        "model": submission.model,
        "bundle_sha256": bundle_sha,
        "scenarios": [
            {"name": spec.scenario, "run_id": str(run.id), "configfile": run.configfile}
            for spec, run in zip(submission.specs, runs, strict=True)
        ],
        "created": datetime.now(UTC).isoformat(),
    }
    submission_dir(project, session.id, index).joinpath(SUBMISSION_NAME).write_text(
        json.dumps(record, indent=2)
    )
    return runs, index


def read_manifest(
    project: Project, session_id: uuid.UUID, key: BundleRunKey
) -> dict[str, Any]:
    """A bundle run's manifest, read back from where `submit_bundle` wrote it."""
    path = (
        session_dir(project, session_id)
        / SESSION_RUNS_DIR
        / str(key.submission)
        / key.scenario
        / MANIFEST_NAME
    )
    manifest: dict[str, Any] = json.loads(path.read_text())
    return manifest


def manifest_relpath(key: BundleRunKey) -> str:
    """A bundle run's manifest path, relative to its session dir."""
    return f"{SESSION_RUNS_DIR}/{key.submission}/{key.scenario}/{MANIFEST_NAME}"


# ── submissions in the database ──────────────────────────────────────────────


def _session_bundle_runs(db: Session, session_id: uuid.UUID) -> list[Run]:
    return list(
        db.scalars(
            select(Run)
            .where(Run.agent_session_id == session_id, Run.kind == "bundle")
            .order_by(Run.created_at.asc())
        )
    )


def submission_runs(db: Session, session_id: uuid.UUID, submission: int) -> list[Run]:
    """One submission's runs in dispatch (scenario) order."""
    return [
        run
        for run in _session_bundle_runs(db, session_id)
        if (key := bundle_run_key(run.configfile or "")) is not None
        and key.submission == submission
    ]


def latest_settled_submission(db: Session, session_id: uuid.UUID) -> int | None:
    """The newest submission every run of which reached a terminal status,
    pass or fail, or None when no submission has settled yet.

    A submission still running does not count, and neither does it hide an
    earlier settled one: the study's oracle is the newest complete set.
    """
    by_submission: dict[int, list[Run]] = {}
    for run in _session_bundle_runs(db, session_id):
        key = bundle_run_key(run.configfile or "")
        if key is not None:
            by_submission.setdefault(key.submission, []).append(run)
    for submission in sorted(by_submission, reverse=True):
        if all(run.status in TERMINAL_STATUSES for run in by_submission[submission]):
            return submission
    return None


def oracle_run_ids(db: Session, session_id: uuid.UUID) -> list[str]:
    """The run ids of the newest settled submission, in scenario order; empty
    when none has settled. The strings a Results figure's source must cite."""
    submission = latest_settled_submission(db, session_id)
    if submission is None:
        return []
    return [str(run.id) for run in submission_runs(db, session_id, submission)]


# ── settlement ───────────────────────────────────────────────────────────────


def _one_fail(code: str, msg: str) -> Verdict:
    verdict = Verdict(checker="bundle-settlement")
    verdict.fail(code, msg)
    return verdict


@dataclass(frozen=True)
class SiblingRun:
    """One run of a submission, as its siblings see it."""

    run_id: str
    scenario: str
    status: str
    verdict: str | None
    network_path: str | None


def _sibling_verdict(
    project: Project, session_id: uuid.UUID, key: BundleRunKey
) -> str | None:
    try:
        return read_manifest(project, session_id, key).get("verdict")
    except (OSError, ValueError):
        return None


def _siblings(
    db: Session, project: Project, session_id: uuid.UUID, submission: int
) -> list[SiblingRun]:
    siblings: list[SiblingRun] = []
    for run in submission_runs(db, session_id, submission):
        key = bundle_run_key(run.configfile or "")
        if key is None:
            continue
        network = _run_network(project, session_id, key)
        siblings.append(
            SiblingRun(
                run_id=str(run.id),
                scenario=key.scenario,
                status=run.status.value,
                verdict=_sibling_verdict(project, session_id, key),
                network_path=network,
            )
        )
    return siblings


def _scenarios_line(siblings: list[SiblingRun]) -> str:
    parts = []
    for sibling in siblings:
        verdict = f" ({sibling.verdict})" if sibling.verdict else ""
        parts.append(f"{sibling.scenario} {sibling.status}{verdict}")
    return "Scenarios: " + "; ".join(parts)


def _verdict_block(
    verdict: BundleVerdict,
    checks: Verdict | None,
    key: BundleRunKey | None,
    siblings: list[SiblingRun],
) -> str:
    lines = [f"Bundle verdict: {verdict}"]
    if verdict != "pass" and checks is not None and checks.findings:
        lines.append(checks.fail_lines())
    if key is not None:
        position = next(
            (i for i, s in enumerate(siblings, start=1) if s.scenario == key.scenario),
            None,
        )
        where = f", scenario {position} of {len(siblings)}" if position else ""
        lines.append(f"Scenario: {key.scenario} (submission {key.submission}{where})")
    if siblings:
        lines.append(_scenarios_line(siblings))
        settled = sum(1 for s in siblings if s.status in _TERMINAL_VALUES)
        complete = settled == len(siblings)
        lines.append(
            "Submission complete: "
            + ("yes" if complete else f"no ({settled} of {len(siblings)} settled)")
        )
    if key is not None:
        lines.append(f"Manifest: {manifest_relpath(key)} (session artifact)")
    return "\n".join(lines)


_TERMINAL_VALUES = frozenset(status.value for status in TERMINAL_STATUSES)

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


def _run_network(
    project: Project, session_id: uuid.UUID, key: BundleRunKey
) -> str | None:
    """The workdir-relative network a bundle run produced, or None."""
    try:
        manifest = read_manifest(project, session_id, key)
    except (OSError, ValueError):
        return None
    _checks, picked = _pick_network(project_dir(project), manifest.get("verify") or [])
    return picked[1] if picked is not None else None


def _settle_completed(
    project: Project, session_id: uuid.UUID, key: BundleRunKey, manifest: dict[str, Any]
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
                outdir = (
                    scenario_run_dir(project, session_id, key.submission, key.scenario)
                    / "extraction"
                )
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
    key: BundleRunKey,
    manifest: dict[str, Any],
    verdict: BundleVerdict,
    checks: Verdict,
) -> None:
    manifest["verdict"] = verdict
    manifest["findings"] = [finding.model_dump() for finding in checks.findings]
    manifest["settled_at"] = datetime.now(UTC).isoformat()
    path = (
        session_dir(project, session_id)
        / SESSION_RUNS_DIR
        / str(key.submission)
        / key.scenario
        / MANIFEST_NAME
    )
    path.write_text(json.dumps(manifest, indent=2))


def _resolve_manifest(
    db: Session, run: Run, key: BundleRunKey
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
        manifest = read_manifest(project, session_id, key)
    except Exception:
        logger.warning(
            "Manifest read failed for run %s (%s)", run.id, key.scenario, exc_info=True
        )
        return _one_fail(
            "manifest-unreadable", f"manifest unreadable: {manifest_relpath(key)}"
        )
    return project, session_id, manifest


def _settle_resolved(
    db: Session,
    run: Run,
    project: Project,
    session_id: uuid.UUID,
    key: BundleRunKey,
    manifest: dict[str, Any],
) -> str:
    """Determine the verdict, rewrite the manifest, and render the text
    block, once the run's project/session/manifest are all in hand."""
    try:
        if run.status in _NO_CHECKS_VERDICT:
            verdict: BundleVerdict = _NO_CHECKS_VERDICT[run.status]
            checks = Verdict(checker="bundle-settlement")
        else:
            verdict, checks = _settle_completed(project, session_id, key, manifest)
    except Exception:  # a checker bug must not break the resume
        logger.warning(
            "Bundle settlement checks failed for run %s", run.id, exc_info=True
        )
        verdict = "infra-error"
        checks = _one_fail(
            "settlement-error", "internal error while running post-run checks"
        )

    try:
        _write_manifest_verdict(project, session_id, key, manifest, verdict, checks)
    except Exception:  # the verdict still reaches the chat
        logger.warning("Manifest rewrite failed for run %s", run.id, exc_info=True)

    siblings = _siblings(db, project, session_id, key.submission)
    return _verdict_block(verdict, checks, key, siblings)


@dataclass(frozen=True)
class BundleRunNetwork:
    """A settled bundle run's network, its place in the submission, and the
    sibling runs it is compared against."""

    network_path: str
    model: str
    scenario: str
    submission: int
    configfile: str
    siblings: list[SiblingRun]


def bundle_run_network(db: Session, run: Run) -> BundleRunNetwork | None:
    """The workdir-relative network a bundle run produced, with its manifest's
    model, its scenario and its siblings, or None when the run is not a
    bundle run or nothing it declared exists on disk."""
    if run.kind != "bundle" or run.configfile is None:
        return None
    key = bundle_run_key(run.configfile)
    if key is None:
        return None
    resolved = _resolve_manifest(db, run, key)
    if isinstance(resolved, Verdict):
        return None
    project, session_id, manifest = resolved
    _checks, picked = _pick_network(project_dir(project), manifest.get("verify") or [])
    if picked is None:
        return None
    return BundleRunNetwork(
        network_path=picked[1],
        model=str(manifest.get("model", "pypsa-eur")),
        scenario=key.scenario,
        submission=key.submission,
        configfile=run.configfile,
        siblings=_siblings(db, project, session_id, key.submission),
    )


def settle_bundle_run(db: Session, run: Run) -> str:
    """Post-run settlement for a bundle run, checks, manifest rewrite, and
    the resume text block reporting the verdict with its siblings' state.

    Genuinely total. Any internal error anywhere in the settlement settles
    as "infra-error" with a one-line reason instead of raising, so a
    settlement bug never breaks the resume sweep.
    """
    key = bundle_run_key(run.configfile or "")
    try:
        if key is None:
            return _verdict_block(
                "infra-error",
                _one_fail(
                    "bundle-run-unlinked", "run's configfile is not a bundle run"
                ),
                None,
                [],
            )

        resolved = _resolve_manifest(db, run, key)
        if isinstance(resolved, Verdict):
            return _verdict_block("infra-error", resolved, key, [])
        project, session_id, manifest = resolved

        return _settle_resolved(db, run, project, session_id, key, manifest)
    except Exception:  # the whole settlement body is guarded
        logger.warning("Bundle settlement crashed for run %s", run.id, exc_info=True)
        return _verdict_block(
            "infra-error",
            _one_fail(
                "settlement-error", "internal error while settling the bundle run"
            ),
            key,
            [],
        )


__all__ = [
    "MANIFEST_NAME",
    "SUBMISSION_NAME",
    "BundleError",
    "BundleRunKey",
    "BundleRunNetwork",
    "BundleSubmission",
    "BundleVerdict",
    "ScenarioRunSpec",
    "SiblingRun",
    "build_run_specs",
    "bundle_run_key",
    "bundle_run_network",
    "fold_config",
    "gate_bundle",
    "latest_settled_submission",
    "manifest_relpath",
    "oracle_run_ids",
    "read_manifest",
    "settle_bundle_run",
    "submission_runs",
    "submit_bundle",
]
