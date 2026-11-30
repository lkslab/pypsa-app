"""The retrieval comparison report: two batches side by side, each delta set
against the A/A noise floor, closed by the adoption rule. Pure text."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from testbench.evals.digest import interval, seed_of
from testbench.evals.pins import Pins

if TYPE_CHECKING:
    from testbench.batches import TrialRow
    from testbench.evals.report import BatchManifest

# One value per trial, or None when the trial does not define the metric.
_Value = Callable[["TrialRow"], float | None]
Batch = tuple["BatchManifest", list["TrialRow"]]

LIFT = 0.05
TOKEN_CUT = 0.30
_UNCOUNTED = ("infra", "sim-error")
_PINS = tuple(Pins.model_fields)
_ACCURACY = ("pass rate", "recall mean", "precision mean", "citation pass rate")
_LIFTED = ("recall mean", "citation pass rate")


def _citation(row: TrialRow) -> float | None:
    results = [e.result for e in row.expectations if e.name == "citations"]
    if not results or results[0] not in ("pass", "fail"):
        return None
    return float(results[0] == "pass")


def _judge(row: TrialRow) -> float | None:
    answer = row.retrieval.answer if row.retrieval else None
    if answer is None or answer.verdict == "unknown":
        return None
    return float(answer.verdict == "pass")


def _precision(row: TrialRow) -> float | None:
    return row.retrieval.precision if row.retrieval else None


def _tokens(row: TrialRow) -> float | None:
    return float(row.tokens.input + row.tokens.output)


@dataclass(frozen=True)
class _Metric:
    name: str
    value: _Value
    rate: bool = False


_METRICS = (
    _Metric(
        "pass rate", lambda r: None if r.passed is None else float(r.passed), rate=True
    ),
    _Metric("recall mean", lambda r: r.retrieval.recall if r.retrieval else None),
    _Metric("precision mean", _precision),
    _Metric("citation pass rate", _citation, rate=True),
    _Metric("judge pass rate", _judge, rate=True),
    _Metric("mean tokens", _tokens),
    _Metric(
        "mean tool calls", lambda r: r.retrieval.tool_calls if r.retrieval else None
    ),
    _Metric(
        "mean cards opened", lambda r: len(r.retrieval.opened) if r.retrieval else None
    ),
    _Metric(
        "mean wall seconds", lambda r: r.retrieval.wall_seconds if r.retrieval else None
    ),
)


@dataclass
class _Line:
    metric: _Metric
    base: float | None
    cand: float | None
    delta: float | None  # points for a rate, the metric's unit otherwise
    floor: float | None
    clears: bool
    unknown: int = 0


def _counted(rows: list[TrialRow]) -> list[TrialRow]:
    return [
        r
        for r in rows
        if r.kind == "retrieval"
        and r.retrieval is not None
        and r.status not in _UNCOUNTED
        and r.passed is not None
    ]


def _by_case(rows: list[TrialRow]) -> dict[str, list[TrialRow]]:
    cases: dict[str, list[TrialRow]] = {}
    for row in rows:
        cases.setdefault(row.case_name, []).append(row)
    return cases


def _values(rows: list[TrialRow], metric: _Metric) -> list[float]:
    return [v for r in rows if (v := metric.value(r)) is not None]


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _floor(metric: _Metric, rows: list[TrialRow], seed: int) -> float | None:
    """The A/A noise floor of `metric` over `rows`: pass@1 - pass^k in points for
    a rate, the half-width of the 90% bootstrap interval otherwise."""
    groups = [
        vals
        for group in _by_case(rows).values()
        if len(vals := _values(group, metric)) > 1
    ]
    if not groups:
        return None
    if metric.rate:
        pooled = [v for g in groups for v in g]
        pass_k = sum(all(v == 1.0 for v in g) for g in groups) / len(groups)
        return max(0.0, (sum(pooled) / len(pooled) - pass_k) * 100)
    ivl = interval(groups, _mean, seed)
    return None if ivl is None else (ivl[1] - ivl[0]) / 2


def _line(
    metric: _Metric,
    base: list[TrialRow],
    cand: list[TrialRow],
    aa: list[TrialRow] | None,
    seed: int,
) -> _Line:
    b, c = _mean(_values(base, metric)), _mean(_values(cand, metric))
    scale = 100 if metric.rate else 1
    delta = None if b is None or c is None else (c - b) * scale
    floor = None if aa is None else _floor(metric, aa, seed)
    clears = delta is not None and floor is not None and abs(delta) > floor
    unknown = (
        sum(metric.value(r) is None for r in [*base, *cand])
        if metric.name == "judge pass rate"
        else 0
    )
    return _Line(metric, b, c, delta, floor, clears, unknown)


def _fmt(line: _Line, value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    sign = "+" if signed else ""
    if line.metric.rate:
        return f"{value:{sign}.0f} pts" if signed else f"{value:.0f}%"
    if line.metric.name == "mean tokens":
        return f"{value:{sign}.0f}"
    return f"{value:{sign}.2f}"


def _table(title: str, lines: list[_Line]) -> list[str]:
    out = [
        f"## {title}",
        "",
        "| metric | baseline | candidate | delta | floor | clears |",
    ]
    out.append("|---|---|---|---|---|---|")
    for line in lines:
        rate = line.metric.rate
        base = None if line.base is None else line.base * (100 if rate else 1)
        cand = None if line.cand is None else line.cand * (100 if rate else 1)
        name = line.metric.name
        if line.unknown:
            name += f" ({line.unknown} unknown excluded)"
        floor = _fmt(line, line.floor) if line.floor is not None else "n/a"
        if rate and line.floor is not None:
            floor = f"{line.floor:.0f} pts"
        out.append(
            f"| {name} | {_fmt(line, base)} | {_fmt(line, cand)} "
            f"| {_fmt(line, line.delta, signed=True)} | {floor} "
            f"| {'yes' if line.clears else 'no'} |"
        )
    return [*out, ""]


def _pin_line(label: str, manifest: BatchManifest) -> str:
    pins = " ".join(f"{n}={getattr(manifest, n) or 'unknown'}" for n in _PINS)
    return f"{label} {manifest.batch}: {pins}"


def _warnings(base: BatchManifest, cand: BatchManifest) -> list[str]:
    out = []
    if base.gold_digest != cand.gold_digest:
        out.append(
            f"warning: gold digest differs ({base.gold_digest} vs {cand.gold_digest})"
        )
    if base.assistant_model != cand.assistant_model:
        out.append(
            "warning: assistant model differs "
            f"({base.assistant_model} vs {cand.assistant_model})"
        )
    return out


def _decide(groups: dict[str, list[_Line]]) -> str:
    tiers = [lines for name, lines in groups.items() if name.startswith("tier ")]
    every = [line for lines in groups.values() for line in lines]
    dropped = [
        f"{line.metric.name}"
        for line in every
        if line.metric.name in _ACCURACY
        and line.delta is not None
        and line.delta < 0
        and line.clears
    ]
    if dropped:
        return f"adopt: no ({', '.join(sorted(set(dropped)))} fell beyond its floor)"
    if not any(line.floor is not None for line in every):
        return "adopt: no (no repeated trials, so no noise floor)"
    for lines in tiers:
        for line in lines:
            lift = LIFT * (100 if line.metric.rate else 1)
            if (
                line.metric.name in _LIFTED
                and line.clears
                and line.delta is not None
                and line.delta >= lift
            ):
                return f"adopt: yes ({line.metric.name} rose and clears its floor)"
    for lines in tiers:
        for line in lines:
            if (
                line.metric.name == "mean tokens"
                and line.base
                and line.cand is not None
                and (line.base - line.cand) / line.base >= TOKEN_CUT
            ):
                return f"adopt: yes (mean tokens fell by at least {TOKEN_CUT:.0%})"
    return "adopt: no (no lift clears its floor and no token cut)"


def _pick(
    rows: list[TrialRow], key: Callable[[TrialRow], str], value: str
) -> list[TrialRow]:
    return [r for r in rows if key(r) == value]


def _only(label: str, cases: set[str]) -> str:
    return f"only in {label}: " + (", ".join(sorted(cases)) if cases else "none")


def build_comparison(baseline: Batch, candidate: Batch, aa: Batch | None) -> str:
    """The markdown report of `candidate` against `baseline`, over the retrieval
    cases both ran, with the floor from `aa` (else the baseline's own repeats)."""
    (bman, brows), (cman, crows) = baseline, candidate
    base_cases = _by_case(_counted(brows))
    cand_cases = _by_case(_counted(crows))
    common = set(base_cases) & set(cand_cases)
    base = [r for r in _counted(brows) if r.case_name in common]
    cand = [r for r in _counted(crows) if r.case_name in common]
    if aa is not None:
        aa_man, aa_rows = aa
        floor_rows = [r for r in _counted(aa_rows) if r.case_name in common]
    else:
        aa_man, floor_rows = bman, base
    seed = seed_of(aa_man)

    head = [
        f"# Compare: {cman.batch} against {bman.batch}",
        "",
        _pin_line("baseline", bman),
        _pin_line("candidate", cman),
        *([_pin_line("a/a", aa_man)] if aa is not None else []),
        *_warnings(bman, cman),
        "",
        _only("baseline", set(base_cases) - common),
        _only("candidate", set(cand_cases) - common),
        f"compared cases: {len(common)}",
        "",
    ]
    groups: dict[str, list[_Line]] = {}
    keyed: list[tuple[str, Callable[[TrialRow], str]]] = [
        ("tier", lambda r: r.tier),
        ("kind", lambda r: r.retrieval.case_kind if r.retrieval else r.kind),
    ]
    for prefix, key in keyed:
        for value in sorted({key(r) for r in [*base, *cand]}):
            groups[f"{prefix} {value}"] = [
                _line(
                    m,
                    _pick(base, key, value),
                    _pick(cand, key, value),
                    _pick(floor_rows, key, value),
                    seed,
                )
                for m in _METRICS
            ]
    body: list[str] = []
    for title, lines in groups.items():
        body += _table(title, lines)
    return "\n".join([*head, *body, _decide(groups)]) + "\n"
