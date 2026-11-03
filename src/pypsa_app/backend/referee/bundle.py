"""The bundle contract: typed Python spec for zygon's contracts/BUNDLE.schema.yaml.

`check_bundle` is the pure seam: bundle YAML text in, a parsed Bundle (or None
on failure) plus a Verdict out. Structural shape comes from the pydantic
models below. The cross-field checks that a type system can't express
(iteration id ordering, supersedes resolution, rung-per-kind) are ported from
zygon's referee/common.py validate_bundle. Anchor drift (shells to git) and
the invocation block (consumed only by later-phase workspace code) are out
of scope here.
"""

import re
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import ErrorDetails

from pypsa_app.backend.referee.specs import SCENARIO_SLUG_RE
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.workflows.profile import VerifyStage

Rung = Literal["L0", "L1", "L2", "L3", "L4", "L5"]

# The run name of a study that declares no scenarios.
DEFAULT_SCENARIO = "study"

# Which boundary-ladder rungs legitimately justify which change kind. Ported
# from zygon referee/common.py KIND_RUNGS (there a dict of sets) minus
# `method_payload`: a cited method's payload tree arrives through the fold,
# like its config entries, never as a bundle change.
KIND_RUNGS: dict[str, tuple[Rung, ...]] = {
    "config": ("L0", "L1"),
    "code": ("L2", "L4", "L5"),
    "rule": ("L4",),
    "data": ("L3",),
}

# The config key that points pypsa-eur's solve at a Linopy hook file. A data
# change staging one is a constraint on the optimisation (a card's L2), not
# a replaced input table (L3), so it may cite either.
HOOK_KEY = "solving.options.custom_extra_functionality"
HOOK_RUNGS: tuple[Rung, ...] = ("L2", "L3")


def is_hook_change(change: "Change") -> bool:
    """Whether a change stages the solve hook: a data change keyed `HOOK_KEY`."""
    return isinstance(change, DataChange) and change.payload.key == HOOK_KEY


def allowed_rungs(change: "Change") -> tuple[Rung, ...]:
    """The boundary-ladder rungs that justify this change."""
    if is_hook_change(change):
        return HOOK_RUNGS
    return KIND_RUNGS.get(change.kind, ())


class _Strict(BaseModel):
    """Contract models refuse undeclared keys, so a misplaced block fails the check."""

    model_config = ConfigDict(extra="forbid")


class Justification(_Strict):
    """The knowledge grounding: which card and rung justify a change.

    `card` is a carrier card id under `book`, or a method id when book is
    `methods`.
    """

    book: str = Field(min_length=1)
    card: str = Field(min_length=1)
    rung: Rung


class VersionAnchor(_Strict):
    """The model submodule commit the bundle was authored against."""

    ref: str = Field(min_length=1)
    date: str = Field(min_length=1)


class ConfigPayload(_Strict):
    key: str
    value: Any
    old_value: Any = None


class CodePayload(_Strict):
    file: str
    anchor: str | None = None
    content: str


class RulePayload(_Strict):
    file: str
    rule_name: str
    content: str


class DataPayload(_Strict):
    target: str
    source: str
    # The dotted config key the fold points at the staged file.
    key: str | None = None


class ConfigChange(_Strict):
    kind: Literal["config"]
    payload: ConfigPayload
    justified_by: Justification
    supersedes: str | None = None


class CodeChange(_Strict):
    kind: Literal["code"]
    payload: CodePayload
    justified_by: Justification
    supersedes: str | None = None


class RuleChange(_Strict):
    kind: Literal["rule"]
    payload: RulePayload
    justified_by: Justification
    supersedes: str | None = None


class DataChange(_Strict):
    kind: Literal["data"]
    payload: DataPayload
    justified_by: Justification
    supersedes: str | None = None


Change = Annotated[
    ConfigChange | CodeChange | RuleChange | DataChange,
    Field(discriminator="kind"),
]


class VerifyNetwork(_Strict):
    """One network artifact a bundle's run must collect for post-run checks."""

    stage: VerifyStage
    path: str = Field(min_length=1)


class Invocation(_Strict):
    """Extra workflow heads a bundle's run must build, beyond the model

    profile. `targets`/`replace_verify_networks` REPLACE the profile's own
    lists, for mode flips that make the profile's heads unbuildable.
    `extra_targets`/`verify_networks` EXTEND them, the default whenever the
    profile's heads stay buildable. Types zygon's contracts/BUNDLE.schema.yaml
    `invocation` block verbatim.
    """

    targets: list[str] | None = None
    extra_targets: list[str] = Field(default_factory=list)
    verify_networks: list[VerifyNetwork] = Field(default_factory=list)
    replace_verify_networks: list[VerifyNetwork] | None = None


class Trigger(_Strict):
    """What prompted an iteration. 'initial' for iteration 1."""

    kind: Literal["initial", "result-observation", "user-request"]
    observed: str | None = None
    source: str | None = None


class ExtractionOutput(_Strict):
    path: str
    contract: str


class ExtractionCitation(_Strict):
    book: str = Field(min_length=1)
    metric: str = Field(min_length=1)


class Extraction(_Strict):
    script: str
    outputs: list[ExtractionOutput] = Field(default_factory=list)
    justified_by: ExtractionCitation


class RunRecord(_Strict):
    """Filled after execution, the only post-hoc mutation on an iteration."""

    path: str
    status: Literal["pending", "ok", "failed"] | None = None
    note: str | None = None


class Scenario(_Strict):
    """One case of a study: a name and only the config changes that differ
    in that case, laid over the iteration's common changes. A study that
    compares nothing declares none and runs as `DEFAULT_SCENARIO`."""

    name: str = Field(pattern=SCENARIO_SLUG_RE)
    changes: list[ConfigChange] = Field(default_factory=list)


class Iteration(_Strict):
    id: int
    trigger: Trigger
    changes: list[Change] = Field(default_factory=list)
    # The scenario set as of this iteration; the newest iteration that
    # declares any replaces the set wholesale (see `effective_scenarios`).
    scenarios: list[Scenario] = Field(default_factory=list)
    extraction: list[Extraction] = Field(default_factory=list)
    run: RunRecord | None = None


class Bundle(_Strict):
    schema_version: str
    problem: str
    model: str = Field(min_length=1)
    version_anchor: VersionAnchor
    # Optional, additive workflow-head overrides applied at submit time.
    # The referee's own checks never branch on it.
    invocation: Invocation | None = None
    # Method cards whose own config entries the fold applies underneath the
    # bundle's changes. Explicit, so the fold is deterministic from the text.
    methods: list[str] = Field(default_factory=list)
    iterations: list[Iteration] = Field(min_length=1)


def is_run_key(key: str) -> bool:
    """Whether a dotted config key lands in pypsa-eur's `run:` block, which
    the harness owns: `run.name` lists the submission's scenarios,
    `run.scenarios` points at the scenarios file the fold writes, and
    `run.shared_resources` is the harness's sharing decision. `custom_rules`
    is harness-owned too: it lists the staged rule files."""
    return key in ("run", "custom_rules") or key.startswith(("run.", "custom_rules."))


# Keys pypsa-eur fixes for a whole submission: the DAG and its collection
# targets are built from the base config, so `validate_scenarios` refuses a
# scenario that changes foresight or the horizons, and dataset versions
# (`data`) resolve once at workflow construction.
GLOBAL_SCENARIO_KEYS: tuple[str, ...] = ("foresight", "planning_horizons", "data")


def is_global_scenario_key(key: str) -> bool:
    """Whether a dotted config key is one a scenario may not vary."""
    return any(key == k or key.startswith(k + ".") for k in GLOBAL_SCENARIO_KEYS)


def _loc_path(error: ErrorDetails) -> str:
    return ".".join(str(part) for part in error["loc"])


def _schema_message(error: ErrorDetails) -> str:
    """One validation error as a finding, hinting where a misplaced key belongs."""
    loc = _loc_path(error)
    if error["type"] != "extra_forbidden":
        return f"{loc}: {error['msg']}" if loc else error["msg"]
    key = str(error["loc"][-1])
    hint = _MISPLACED_HINTS.get(key)
    msg = f"{loc}: unknown key '{key}'"
    return f"{msg}; {hint}" if hint else msg


# Keys with one legal home in the contract, for the unknown-key message.
_MISPLACED_HINTS: dict[str, str] = {
    "invocation": "invocation belongs at the bundle's top level, beside methods",
    "methods": "methods belongs at the bundle's top level, beside invocation",
    "version_anchor": "version_anchor belongs at the bundle's top level",
    "scenarios": "scenarios belongs on an iteration, beside its changes",
    "changes": "changes belongs on an iteration or a scenario",
    "extraction": "extraction belongs on an iteration, beside its changes",
    "trigger": "trigger belongs on an iteration, beside its changes",
    "recipe": "justified_by names a card (a carrier or method id); recipe is gone",
}


def _check_trigger(iteration: Iteration, verdict: Verdict) -> None:
    trigger = iteration.trigger
    if iteration.id == 1 and trigger.kind != "initial":
        verdict.fail("trigger-initial", "iteration 1 trigger must be 'initial'")
    elif iteration.id != 1 and trigger.kind == "initial":
        verdict.fail(
            "trigger-initial",
            f"iteration {iteration.id}: only iteration 1 may be 'initial'",
        )
    if trigger.kind == "result-observation" and not trigger.source:
        verdict.fail(
            "trigger-source",
            f"iteration {iteration.id}: result-observation must cite a source artifact",
        )


def _check_cross_field(bundle: Bundle, verdict: Verdict) -> None:
    """Checks a type system can't express, ported from common.validate_bundle."""
    ids = [iteration.id for iteration in bundle.iterations]
    if ids != list(range(1, len(ids) + 1)):
        verdict.fail("iteration-ids", f"ids must be 1..N append-only, got {ids}")

    addresses: set[str] = set()
    # file -> addresses of code/rule changes that have touched it so far.
    file_history: dict[str, list[str]] = {}
    for iteration in bundle.iterations:
        _check_trigger(iteration, verdict)

        for idx, change in enumerate(iteration.changes):
            addr = f"{iteration.id}/{idx}"
            sup = change.supersedes
            if sup is not None:
                if not re.fullmatch(r"\d+/\d+", sup):
                    verdict.fail(
                        "supersedes-format",
                        f"{addr}: supersedes must look like "
                        f"'<iteration>/<index>', got {sup!r}",
                    )
                elif sup not in addresses:
                    verdict.fail(
                        "supersedes-target",
                        f"{addr}: supersedes {sup} which does not precede it",
                    )

            allowed = allowed_rungs(change)
            if change.justified_by.rung not in allowed:
                verdict.fail(
                    "kind-rung-mismatch",
                    f"{addr}: a '{change.kind}' change cannot be justified by "
                    f"{change.justified_by.rung} (allowed: {list(allowed)})",
                )

            if isinstance(change, ConfigChange) and is_run_key(change.payload.key):
                verdict.fail("run-key-reserved", _run_key_msg(addr, change))

            if (
                isinstance(change, DataChange)
                and change.payload.key is not None
                and is_run_key(change.payload.key)
            ):
                verdict.fail("run-key-reserved", _run_key_msg(addr, change))

            if isinstance(change, (CodeChange, RuleChange)):
                touched = change.payload.file
                prior = file_history.get(touched, [])
                if prior and sup not in prior:
                    verdict.fail(
                        "unsuperseded-revision",
                        f"{addr}: touches {touched} already changed by "
                        f"{prior[-1]} without superseding it. code/rule "
                        "revisions replace wholesale, never merge",
                    )
                file_history.setdefault(touched, []).append(addr)

            addresses.add(addr)

        _check_scenarios(iteration, verdict)


def _run_key_msg(addr: str, change: ConfigChange | DataChange) -> str:
    return (
        f"{addr}: '{change.payload.key}' is set by the harness for the "
        "submission (run.*, custom_rules), never by a bundle"
    )


def _check_scenarios(iteration: Iteration, verdict: Verdict) -> None:
    """Scenario names are unique per iteration, never the no-scenario run
    name when there is more than one, and scenario changes are plain config
    changes: no supersession, no run keys, none of the keys pypsa-eur fixes
    for the whole submission."""
    seen: set[str] = set()
    for scenario in iteration.scenarios:
        if scenario.name in seen:
            verdict.fail(
                "scenario-duplicate",
                f"iteration {iteration.id}: scenario '{scenario.name}' declared twice",
            )
        seen.add(scenario.name)
        if scenario.name == DEFAULT_SCENARIO and len(iteration.scenarios) > 1:
            verdict.fail(
                "scenario-name-reserved",
                f"iteration {iteration.id}: '{DEFAULT_SCENARIO}' is the run name "
                "of a study without scenarios, name this case after what it is",
            )
        for idx, change in enumerate(scenario.changes):
            addr = f"{iteration.id}/{scenario.name}/{idx}"
            if change.supersedes is not None:
                verdict.fail(
                    "scenario-supersedes",
                    f"{addr}: a scenario change cannot supersede, a later "
                    "iteration redeclares the scenario set instead",
                )
            if change.justified_by.rung not in KIND_RUNGS["config"]:
                verdict.fail(
                    "kind-rung-mismatch",
                    f"{addr}: a 'config' change cannot be justified by "
                    f"{change.justified_by.rung} "
                    f"(allowed: {list(KIND_RUNGS['config'])})",
                )
            if is_run_key(change.payload.key):
                verdict.fail("run-key-reserved", _run_key_msg(addr, change))
            elif is_global_scenario_key(change.payload.key):
                verdict.fail(
                    "scenario-key-global",
                    f"{addr}: '{change.payload.key}' is fixed for the whole "
                    "submission (pypsa-eur builds the DAG from the base config): "
                    "set it in the common changes, or run it as a separate study",
                )


def check_bundle(text: str) -> tuple[Bundle | None, Verdict]:
    """Parse and structurally validate a bundle. Pure: text in, verdict out."""
    verdict = Verdict(checker="bundle")

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        verdict.fail("schema", f"invalid yaml: {e}")
        return None, verdict

    try:
        bundle = Bundle.model_validate(raw)
    except ValidationError as e:
        for error in e.errors():
            verdict.fail("schema", _schema_message(error))
        return None, verdict

    _check_cross_field(bundle, verdict)
    return bundle, verdict


def fold(bundle: Bundle) -> list[tuple[str, Change]]:
    """Effective (address, change) pairs: config changes last-write-wins per
    key, everything else dropped when a later change supersedes it.

    Ported from zygon's common.fold. Config changes collapse to the last
    write per key, addressed by that write's own `"{iteration.id}/{idx}"`.
    """
    superseded: set[str] = set()
    flat: list[tuple[str, Change]] = []
    for iteration in bundle.iterations:
        for idx, change in enumerate(iteration.changes):
            addr = f"{iteration.id}/{idx}"
            if change.supersedes is not None:
                superseded.add(change.supersedes)
            flat.append((addr, change))

    effective: list[tuple[str, Change]] = []
    config_last: dict[str, tuple[str, Change]] = {}
    for addr, change in flat:
        if addr in superseded:
            continue
        if isinstance(change, ConfigChange):
            config_last[change.payload.key] = (addr, change)
        else:
            effective.append((addr, change))
    effective.extend(config_last.values())
    return effective


def effective_scenarios(bundle: Bundle) -> list[Scenario]:
    """The study's scenario set: the newest iteration that declares any
    scenario wins wholesale; empty when no iteration declares one."""
    for iteration in reversed(bundle.iterations):
        if iteration.scenarios:
            return list(iteration.scenarios)
    return []


def fold_scenario(
    iteration_id: int, scenario: Scenario
) -> list[tuple[str, ConfigChange]]:
    """A scenario's effective (address, change) pairs, last-write-wins per
    key, addressed `"{iteration.id}/{name}/{idx}"`."""
    last: dict[str, tuple[str, ConfigChange]] = {}
    for idx, change in enumerate(scenario.changes):
        last[change.payload.key] = (f"{iteration_id}/{scenario.name}/{idx}", change)
    return list(last.values())


def scenario_iteration_id(bundle: Bundle) -> int:
    """The id of the iteration whose scenario set is in effect, or the last
    iteration's when none declares any."""
    for iteration in reversed(bundle.iterations):
        if iteration.scenarios:
            return iteration.id
    return bundle.iterations[-1].id
