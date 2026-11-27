"""Deterministic per-interview metrics: what can be counted without a model.

The review (an LLM pass) reads these alongside the dialog; the metrics are
what a batch trends over time, the review what a person reads.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from testbench.client import TokenTotals
from testbench.evals.outcome import Metrics

if TYPE_CHECKING:
    from testbench.evals.outcome import TurnRecord
    from testbench.evals.personas import Persona

_TOOL_RULE = re.compile(r"^tool:(?P<name>[A-Za-z0-9_]+)(?::(?P<args>.+))?$")
_CHART_LINE = re.compile(r"^\s*::chart\{", re.M)
_ERROR_SUMMARY = re.compile(r'^\s*\{\s*"error"')


def _tool_rule_hits(persona: Persona, turns: list[TurnRecord]) -> list[str]:
    """Which `tool:<name>[:<args substring>]` must-not entries a call matched."""
    hits: list[str] = []
    for entry in persona.must_not:
        match = _TOOL_RULE.match(entry.strip())
        if match is None:
            continue
        name, needle = match.group("name"), match.group("args")
        for turn in turns:
            for call in turn.tool_calls:
                if call.name != name:
                    continue
                if needle is None or needle in json.dumps(call.args, sort_keys=True):
                    hits.append(entry)
                    break
            else:
                continue
            break
    return hits


def compute_metrics(
    persona: Persona,
    turns: list[TurnRecord],
    *,
    done: bool,
    turn_cap: int,
    report_markdown: str | None,
) -> Metrics:
    """Fold the interview's turns into counts."""
    tool_calls: dict[str, int] = {}
    calls_by_agent: dict[str, int] = {}
    tool_errors = 0
    tokens = TokenTotals()
    for turn in turns:
        tokens = tokens + turn.tokens
        for call in turn.tool_calls:
            tool_calls[call.name] = tool_calls.get(call.name, 0) + 1
            agent = call.agent or "bob"
            calls_by_agent[agent] = calls_by_agent.get(agent, 0) + 1
            if _ERROR_SUMMARY.match(call.summary):
                tool_errors += 1
    sent = [turn for turn in turns if turn.user is not None]
    return Metrics(
        turns_used=len(sent),
        done=done,
        max_turns_hit=not done and len(sent) >= turn_cap,
        tool_calls=tool_calls,
        calls_by_agent=calls_by_agent,
        tool_errors=tool_errors,
        error_turns=sum(1 for turn in turns if turn.status == "error"),
        figures=sum(len(turn.figure_ids) for turn in turns),
        custom_figures=len({fid for turn in turns for fid in turn.custom_figure_ids}),
        report_charts=(
            len(_CHART_LINE.findall(report_markdown))
            if report_markdown is not None
            else None
        ),
        must_not_hits=_tool_rule_hits(persona, turns),
        assistant_chars=sum(len(turn.text) for turn in turns),
        tokens=tokens,
    )
