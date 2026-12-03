"""The batch digest: per-tier pass rates with bootstrap intervals, pass^k, a
per-case table, under a character budget. Pure; modelled on forge's bench
digest. It is the only text a later LLM summary is given."""

from __future__ import annotations

import hashlib
import random
from typing import TYPE_CHECKING

from pydantic import BaseModel

from testbench.evals.gate import GateResult, counted
from testbench.evals.pins import Pins
from testbench.evals.pricing import unpriced_local

if TYPE_CHECKING:
    from collections.abc import Callable

    from testbench.batches import TrialRow
    from testbench.evals.report import BatchManifest

BUDGET = 20_000
RESAMPLES = 2000
LEVEL = 0.90
_PINS = tuple(Pins.model_fields)
_HEADER = "| case | tier | trials | passes | failed expectations | reused |"
_RULE = "|---|---|---|---|---|---|"
_NOT_FAILED = ("pass", "skipped")


def pins_of(manifest: BatchManifest) -> Pins:
    """The manifest's pins, with `unknown` for any not yet resolved."""
    return Pins(**dict(_pins(manifest)))


def _pins(manifest: BatchManifest) -> list[tuple[str, str]]:
    return [(name, str(getattr(manifest, name) or "unknown")) for name in _PINS]


def seed_of(manifest: BatchManifest) -> int:
    """The bootstrap seed: the sha256 of the pins and the batch name."""
    parts = [f"{name}={value}" for name, value in _pins(manifest)]
    digest = hashlib.sha256("\n".join([*parts, manifest.batch]).encode())
    return int(digest.hexdigest()[:16], 16)


def interval(
    groups: list[list[float]],
    stat: Callable[[list[float]], float | None],
    seed: int,
) -> tuple[float, float] | None:
    """The central `LEVEL` bootstrap interval of `stat` over `groups`, one list
    of trial values per case. Each resample draws cases with replacement,
    then each drawn case's trials with replacement. `None` when fewer than 90%
    of the resamples are defined."""
    if not groups:
        return None
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    values = []
    for _ in range(RESAMPLES):
        drawn: list[float] = []
        for group in (rng.choice(groups) for _ in groups):
            drawn += [rng.choice(group) for _ in group]
        value = stat(drawn)
        if value is not None:
            values.append(value)
    if len(values) < 0.9 * RESAMPLES:
        return None
    values.sort()
    count = len(values)
    tail = round((1 - LEVEL) / 2, 9)
    return values[int(tail * count)], values[min(count - 1, int((1 - tail) * count))]


def _rate(outcomes: list[float]) -> float | None:
    return sum(outcomes) / len(outcomes) if outcomes else None


def _pct(value: float) -> str:
    return f"{round(value * 100)}%"


_counted = counted


def _by_case(rows: list[TrialRow]) -> dict[str, list[TrialRow]]:
    cases: dict[str, list[TrialRow]] = {}
    for row in rows:
        cases.setdefault(row.case_name, []).append(row)
    return cases


def _tier_section(tier: str, rows: list[TrialRow], seed: int) -> list[str]:
    counted = [row for row in rows if _counted(row)]
    cases = {
        name: [bool(r.passed) for r in group if _counted(r)]
        for name, group in _by_case(rows).items()
    }
    groups: list[list[float]] = [
        [float(o) for o in outcomes] for outcomes in cases.values() if outcomes
    ]
    passes = [row for row in counted if row.passed]
    lines = [f"## {tier}", ""]
    if counted:
        rate = len(passes) / len(counted)
        ivl = interval(groups, _rate, seed)
        span = f" [{_pct(ivl[0])}-{_pct(ivl[1])}]" if ivl else ""
        lines.append(
            f"pass rate: {_pct(rate)}{span} ({len(passes)}/{len(counted)} counted)"
        )
    else:
        lines.append("pass rate: n/a (0 counted)")
    lines.append(f"sim-error: {sum(r.status == 'sim-error' for r in rows)}")
    lines.append(f"infra: {sum(r.status == 'infra' for r in rows)}")
    costs = [r.cost_eur for r in passes if r.cost_eur is not None]
    cost = f"{sum(costs) / len(passes):.2f} EUR" if costs and passes else "n/a"
    lines.append(f"cost per pass: {cost}")
    repeated = {name: o for name, o in cases.items() if len(o) > 1}
    if repeated:
        full = sum(all(o) for o in repeated.values())
        lines.append(
            f"pass^k: {_pct(full / len(repeated))} of {len(repeated)} cases "
            "with more than one trial"
        )
        lines += [
            f"- {name}: pass^{len(o)} {'yes' if all(o) else 'no'}"
            for name, o in sorted(repeated.items())
        ]
    return lines


class AASplit(BaseModel):
    """Pass rate per half of an A/A batch; `diff` is A minus B."""

    rate_a: float
    rate_b: float
    n_a: int
    n_b: int
    diff: float
    interval: tuple[float, float] | None


def _halves(rows: list[TrialRow]) -> list[tuple[list[bool], list[bool]]]:
    cases: dict[str, tuple[list[bool], list[bool]]] = {}
    for name, group in _by_case(rows).items():
        a = [bool(r.passed) for r in group if _counted(r) and r.trial_index % 2 == 1]
        b = [bool(r.passed) for r in group if _counted(r) and r.trial_index % 2 == 0]
        if a or b:
            cases[name] = (a, b)
    return list(cases.values())


def _diff(halves: list[tuple[list[bool], list[bool]]]) -> float | None:
    a = [o for half, _ in halves for o in half]
    b = [o for _, half in halves for o in half]
    if not a or not b:
        return None
    return sum(a) / len(a) - sum(b) / len(b)


def aa_split(rows: list[TrialRow], seed: int) -> AASplit | None:
    """Odd trial indexes are half A, even ones half B; uncounted rows are left
    out. The interval resamples cases, then each case's A and B trials, with
    replacement. `None` when either half has no counted trial."""
    halves = _halves(rows)
    diff = _diff(halves)
    if diff is None:
        return None
    a = [o for half, _ in halves for o in half]
    b = [o for _, half in halves for o in half]
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    values = []
    for _ in range(RESAMPLES):
        drawn = []
        for half_a, half_b in (rng.choice(halves) for _ in halves):
            drawn.append(
                (
                    [rng.choice(half_a) for _ in half_a],
                    [rng.choice(half_b) for _ in half_b],
                )
            )
        value = _diff(drawn)
        if value is not None:
            values.append(value)
    ivl = None
    if len(values) >= 0.9 * RESAMPLES:
        values.sort()
        tail = round((1 - LEVEL) / 2, 9)
        ivl = (
            values[int(tail * len(values))],
            values[min(len(values) - 1, int((1 - tail) * len(values)))],
        )
    return AASplit(
        rate_a=sum(a) / len(a),
        rate_b=sum(b) / len(b),
        n_a=len(a),
        n_b=len(b),
        diff=diff,
        interval=ivl,
    )


def _signed(value: float) -> str:
    return f"{round(value * 100):+d} pts"


def _aa_section(rows: list[TrialRow], seed: int) -> list[str]:
    split = aa_split(rows, seed)
    lines = ["## A/A", ""]
    if split is None:
        return [*lines, "n/a (a half has no counted trials)"]
    span = (
        f" [{_signed(split.interval[0])} to {_signed(split.interval[1])}]"
        if split.interval
        else ""
    )
    return [
        *lines,
        f"half A (odd trials): {_pct(split.rate_a)} ({split.n_a} counted)",
        f"half B (even trials): {_pct(split.rate_b)} ({split.n_b} counted)",
        f"difference A-B: {_signed(split.diff)}{span}",
        "noise floor: a change smaller than this interval is not a signal",
    ]


def _gate_line(gate: GateResult) -> str:
    if gate.inert:
        return "gate: inert (k or threshold unset)"
    share = f"{gate.passing}/{gate.cases} cases pass^{gate.k}"
    if gate.cases:
        share += f" ({_pct(gate.passing / gate.cases)})"
    verdict = "failed" if gate.failed else "passed"
    line = (
        f"gate: {share} {'below' if gate.failed else 'at or above'} "
        f"threshold {_pct(gate.threshold or 0)}: {verdict}"
    )
    if gate.short:
        line += f"; fewer than {gate.k} counted trials, left out: " + ", ".join(
            gate.short
        )
    return line


def _failed_names(rows: list[TrialRow]) -> list[str]:
    names: list[str] = []
    for row in rows:
        for exp in row.expectations:
            if exp.result not in _NOT_FAILED and exp.name not in names:
                names.append(exp.name)
    return names


def _case_lines(rows: list[TrialRow], *, names: bool, passing: bool) -> list[str]:
    lines = []
    for case, group in sorted(_by_case(rows).items()):
        counted = [r for r in group if _counted(r)]
        passes = sum(bool(r.passed) for r in counted)
        if not passing and counted and passes == len(counted):
            continue
        failed = _failed_names(group)
        cell = (
            ", ".join(failed) if names else (f"{len(failed)} failed" if failed else "")
        )
        reused = "reused" if any(r.reused for r in group) else ""
        tier = group[0].tier
        lines.append(
            f"| {case} | {tier} | {len(group)} | {passes} | {cell} | {reused} |"
        )
    return lines


def _render(head: list[str], table: list[str], cut: int = 0) -> str:
    lines = [*head, "", "## cases", "", _HEADER, _RULE, *table]
    if cut:
        lines.append(f"... {cut} more cases cut")
    return "\n".join(lines) + "\n"


def _unpriced(manifest: BatchManifest, rows: list[TrialRow]) -> list[str]:
    """The resources without a price: the console's missing sim and judge rates
    and what the app reported across the batch's rows, reused ones included."""
    names = set(unpriced_local(pins_of(manifest), manifest.prices))
    for row in rows:
        if row.cost_parts is not None:
            names.update(row.cost_parts.unpriced)
    return sorted(names)


def build(manifest: BatchManifest, rows: list[TrialRow], gate: GateResult) -> str:
    """The digest of one batch's rows, shrunk to `BUDGET` in a fixed order:
    failed names become counts, passing cases leave the table, then the table
    is cut. The header and the per-tier totals always stay."""
    seed = seed_of(manifest)
    head = [
        f"# Digest: {manifest.batch}",
        "",
        "pins: " + " ".join(f"{n}={v}" for n, v in _pins(manifest)),
        f"trials: {len(rows)}",
        "unpriced: " + (", ".join(_unpriced(manifest, rows)) or "none"),
        _gate_line(gate),
    ]
    if manifest.commit_drift is not None:
        drift = manifest.commit_drift
        head.append(f"commit drift: {drift.pinned} -> {drift.seen}")
    if manifest.aa:
        head += ["", *_aa_section(rows, seed)]
    for tier in sorted({row.tier for row in rows}):
        head += ["", *_tier_section(tier, [r for r in rows if r.tier == tier], seed)]
    for names, passing in ((True, True), (False, True), (False, False)):
        text = _render(head, _case_lines(rows, names=names, passing=passing))
        if len(text) <= BUDGET:
            return text
    table = _case_lines(rows, names=False, passing=False)
    total = len(table)
    while table and len(_render(head, table, total - len(table))) > BUDGET:
        table.pop()
    return _render(head, table, total - len(table))
