"""The study's wire shapes: the verdict family, specs entries and the bundle contract.

The bundle is config-only, what it names is what executes. Every class refuses
undeclared keys, so a misplaced block fails at the tool boundary.
"""

from typing import Any, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from knowledge import Rung, VerifyStage
from pypsa_app.backend.models import RunJobCauseClass

__all__ = [
    "CONFIG_RUNGS",
    "Bundle",
    "ConfigChange",
    "Finding",
    "Invocation",
    "JsonLike",
    "Justification",
    "Level",
    "RunJobCauseClass",
    "SpecsEntry",
    "SpecsResult",
    "Stage",
    "StudyCheck",
    "StudyVerdict",
    "Trigger",
    "Verdict",
    "VerifyNetwork",
    "VersionAnchor",
]

Level = Literal["pass", "warn", "fail", "skip"]
# Which phase of the study a check runs at.
Stage = Literal["scoping", "pre-bundle", "post-oracle"]
# How a submitted run settles.
StudyVerdict = Literal["pass", "fail", "transient", "infra-error"]
# The boundary-ladder rungs a config change may cite.
CONFIG_RUNGS: tuple[Rung, ...] = ("L0", "L1")

_LEVELS: tuple[Level, ...] = get_args(Level)

# A JSON value with a schema every provider accepts: `Any` renders a property
# without a `type`, which OpenAI's function-schema validation refuses.
type JsonLike = str | int | float | bool | list[Any] | dict[str, Any] | None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Finding(_Strict):
    """One reported line: a level, a stable code, and a human message."""

    level: Level
    code: str
    msg: str


class Verdict(_Strict):
    """One checker's findings. FAIL-level findings are what fails the run."""

    checker: str
    findings: list[Finding] = Field(default_factory=list)

    def ok(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="pass", code=code, msg=msg))

    def warn(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="warn", code=code, msg=msg))

    def fail(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="fail", code=code, msg=msg))

    def skip(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="skip", code=code, msg=msg))

    def merge(self, other: "Verdict") -> None:
        """Absorb another verdict's findings, keeping this one's checker name."""
        self.findings.extend(other.findings)

    @property
    def failed(self) -> bool:
        return any(finding.level == "fail" for finding in self.findings)

    def fail_lines(self) -> str:
        """Zygon's report format: one line per failure, then a count summary."""
        lines = [
            f"[FAIL] {finding.code}: {finding.msg}"
            for finding in self.findings
            if finding.level == "fail"
        ]
        counts = dict.fromkeys(_LEVELS, 0)
        for finding in self.findings:
            counts[finding.level] += 1
        summary = f"-- {self.checker}: " + ", ".join(
            f"{counts[level]} {level}" for level in _LEVELS
        )
        lines.append(summary)
        return "\n".join(lines)


class SpecsEntry(_Strict):
    """One settled key: the agreed value and the one-line reason for it."""

    value: Any = None
    why: str = ""


class Justification(_Strict):
    """The cookbook grounding: which card and rung justify a change."""

    book: str = Field(min_length=1)
    card: str = Field(min_length=1)
    rung: Rung


class VersionAnchor(_Strict):
    """The model submodule commit the bundle was authored against."""

    ref: str = Field(min_length=1)
    date: str = Field(min_length=1)


class VerifyNetwork(_Strict):
    """One network artifact a bundle's run must collect for post-run checks."""

    stage: VerifyStage
    path: str = Field(min_length=1)


class Invocation(_Strict):
    """Extra workflow heads a bundle's run must build, beyond the model's profile.

    `targets` and `replace_verify_networks` replace the profile's lists, the
    other two extend them.
    """

    targets: list[str] | None = None
    extra_targets: list[str] = Field(default_factory=list)
    verify_networks: list[VerifyNetwork] = Field(default_factory=list)
    replace_verify_networks: list[VerifyNetwork] | None = None


class Trigger(_Strict):
    """What prompted a submission after the first: which prior run it follows."""

    kind: Literal["refinement", "sensitivity"]
    prior_run_id: UUID
    observed: str = ""


class ConfigChange(_Strict):
    """One config write: a dotted key, its new value, and the card that justifies it."""

    kind: Literal["config"] = "config"
    key: str = Field(min_length=1)
    value: JsonLike
    old_value: JsonLike = None
    justified_by: Justification


class Bundle(_Strict):
    """The full contract a run executes: config changes onto the model's base config."""

    model: str = Field(min_length=1)
    version_anchor: VersionAnchor
    invocation: Invocation | None = None
    trigger: Trigger | None = None
    changes: list[ConfigChange] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_write_per_key(self) -> "Bundle":
        seen: set[str] = set()
        for change in self.changes:
            if change.key in seen:
                msg = (
                    f"duplicate change for key '{change.key}': "
                    "one write per key, there is no fold"
                )
                raise ValueError(msg)
            seen.add(change.key)
        return self


class SpecsResult(_Strict):
    """The specs entries at a stage and the verdict on them."""

    stage: Stage
    specs: dict[str, SpecsEntry]
    verdict: Verdict


class StudyCheck(_Strict):
    """Every check at the current stage: the specs, and the bundle once one exists."""

    stage: Stage
    specs: Verdict
    bundle: Verdict | None
    passed: bool


class Fix(_Strict):
    """A config change a subagent applied."""

    file: str
    key: str
    old_value: str = ""
    new_value: str
    why: str


class ReviewFinding(_Strict):
    """One problem the bundle reviewer found.

    `target` is a change key or `"frame"`, `evidence` a checkout `path:line` or
    a card id.
    """

    severity: Literal["blocking", "advisory"]
    target: str
    problem: str
    evidence: str
    fix: Fix | None = None


class BundleReview(_Strict):
    """The reviewer's complete verdict on one bundle."""

    findings: list[ReviewFinding] = Field(default_factory=list)
    dry_run_ok: bool = False
    dry_run_tail: str = ""
    plain_summary: str
    outcome: Literal["reviewed"] = "reviewed"


class NotReviewable(_Strict):
    """The bundle cannot be reviewed."""

    outcome: Literal["not_reviewable"]
    reason: str
