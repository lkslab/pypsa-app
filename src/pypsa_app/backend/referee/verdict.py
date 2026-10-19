"""The referee's result type: a PASS/WARN/FAIL/SKIP collector.

Ports zygon's referee/common.py Report, replacing the print-based emit()
with a structured Verdict that callers render or inspect programmatically.
"""

from typing import Literal, get_args

from pydantic import BaseModel, Field

Level = Literal["pass", "warn", "fail", "skip"]
# Which phase of the harness a check runs at (later tasks route on this).
Stage = Literal["scoping", "pre-bundle", "post-oracle"]

# The cause classes a failed job is filed under.
CauseClass = Literal[
    "config",
    "input-data",
    "solver",
    "resource-kill",
    "external-transient",
    "scheduler-infra",
    "unknown",
]
CAUSE_CLASSES: tuple[str, ...] = get_args(CauseClass)

_LEVELS: tuple[Level, ...] = ("pass", "warn", "fail", "skip")


class Finding(BaseModel):
    """One reported line: a level, a stable code, and a human message."""

    level: Level
    code: str
    msg: str


class Verdict(BaseModel):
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
        """Zygon's report format: one '[FAIL] code: msg' line per failure,
        then a trailing '-- checker: N pass, N warn, N fail, N skip' summary."""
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
