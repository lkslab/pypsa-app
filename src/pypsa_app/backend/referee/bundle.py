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

from pypsa_app.backend.referee.verdict import Verdict

Rung = Literal["L0", "L1", "L2", "L3", "L4", "L5"]
ModelName = Literal["pypsa-eur", "pypsa-earth"]

# Which boundary-ladder rungs legitimately justify which change kind. Ported
# verbatim from zygon referee/common.py KIND_RUNGS (there a dict of sets).
KIND_RUNGS: dict[str, tuple[Rung, ...]] = {
    "config": ("L0", "L1"),
    "code": ("L2", "L4", "L5"),
    "rule": ("L4",),
    "data": ("L3",),
    "method_payload": ("L4", "L5"),
}


class _Strict(BaseModel):
    """Every contract model refuses keys it does not declare, so a block in
    the wrong place (an `invocation` inside an iteration) fails the schema
    check instead of being dropped on the floor."""

    model_config = ConfigDict(extra="forbid")


class Justification(_Strict):
    """The cookbook grounding: which card and rung justify a change."""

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


class MethodPayloadPayload(_Strict):
    method: str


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


class MethodPayloadChange(_Strict):
    kind: Literal["method_payload"]
    payload: MethodPayloadPayload
    justified_by: Justification
    supersedes: str | None = None


Change = Annotated[
    ConfigChange | CodeChange | RuleChange | DataChange | MethodPayloadChange,
    Field(discriminator="kind"),
]


VerifyStage = Literal["prepared", "solved", "collected"]


class VerifyNetwork(_Strict):
    """One network artifact a bundle's run must collect for post-run checks."""

    stage: VerifyStage
    path: str = Field(min_length=1)


class Invocation(_Strict):
    """Extra workflow heads a bundle's run must build, beyond the model's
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


class Iteration(_Strict):
    id: int
    trigger: Trigger
    changes: list[Change] = Field(default_factory=list)
    extraction: list[Extraction] = Field(default_factory=list)
    run: RunRecord | None = None


class Bundle(_Strict):
    schema_version: str
    problem: str
    model: ModelName
    version_anchor: VersionAnchor
    # Optional, additive workflow-head overrides applied at submit time.
    # The referee's own checks never branch on it.
    invocation: Invocation | None = None
    iterations: list[Iteration] = Field(min_length=1)


def _loc_path(error: ErrorDetails) -> str:
    return ".".join(str(part) for part in error["loc"])


def _schema_message(error: ErrorDetails) -> str:
    """One validation error as a finding. An unknown key names the place it
    was found and, for the blocks the Runner tends to misplace, where the
    contract wants it instead."""
    loc = _loc_path(error)
    if error["type"] != "extra_forbidden":
        return f"{loc}: {error['msg']}" if loc else error["msg"]
    key = str(error["loc"][-1])
    hint = _MISPLACED_HINTS.get(key)
    msg = f"{loc}: unknown key '{key}'"
    return f"{msg}; {hint}" if hint else msg


# Keys with one legal home in the contract, for the unknown-key message.
_MISPLACED_HINTS: dict[str, str] = {
    "invocation": "invocation belongs at the bundle's top level",
    "version_anchor": "version_anchor belongs at the bundle's top level",
    "changes": "changes belongs on an iteration",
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

            allowed = KIND_RUNGS.get(change.kind, ())
            if change.justified_by.rung not in allowed:
                verdict.fail(
                    "kind-rung-mismatch",
                    f"{addr}: a '{change.kind}' change cannot be justified by "
                    f"{change.justified_by.rung} (allowed: {list(allowed)})",
                )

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
