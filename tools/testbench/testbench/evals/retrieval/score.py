"""Mechanical scoring of one retrieval trial: card opens and citations.

Pure over a recorded run (the stored message parts and the answer text), so the
tests feed hand-written part logs.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from testbench.client import ToolCall

if TYPE_CHECKING:
    from testbench.evals.outcome import ExpectationResult
    from testbench.evals.retrieval.gold import GoldCase, GoldSet, RegistryQuery

ENUMERATION_LIMIT = 12
_QUERY_POLICY = "query_policy"
_SIMPLE_OPENS = {
    "get_topic_card": ("topics", "topic_id"),
    "get_carrier": ("carriers", "carrier_id"),
    "get_method": ("methods", "method_id"),
}
_CARD_TOOLS = frozenset({*_SIMPLE_OPENS, "get_data_quality", "get_input_figures"})
_CITATION_RE = re.compile(
    r"\[(topics|carriers|methods|inputs|data_quality)/"
    r"(?:(?:demand|generation_conversion)/)?([A-Za-z0-9][\w-]*)"
    r"(?:@([0-9a-f]{7,40}))?\]"
)
_BOOK_RE = re.compile(r"^(carriers)/(?:demand|generation_conversion)/")


class AnswerVerdict(BaseModel):
    """The diagnostic answer judge's verdict on one trial."""

    verdict: Literal["pass", "fail", "unknown"]
    reason: str
    judge_model: str


class Citation(BaseModel):
    ref: str
    anchor: str | None


class RetrievalScore(BaseModel):
    case_id: str
    case_kind: str
    tier: str
    opened: list[str]
    recall: float
    precision: float | None
    must_not_hits: list[str]
    enumerated: bool
    citations: list[Citation]
    ghost_citations: list[str]
    uncited_fact_cards: list[str]
    missing_units: list[str]
    tool_calls: int
    card_batches: list[int]
    wall_seconds: float
    answer: AnswerVerdict | None = None
    missed_cards: list[str] = []


def _norm(ref: str) -> str:
    """A card ref without its carrier book, the form opens and citations share."""
    return _BOOK_RE.sub(r"\1/", ref)


def _tool_calls(parts: list[dict[str, Any]]) -> list[ToolCall]:
    return [
        ToolCall(
            id=str(p.get("id", "")),
            name=str(p.get("name", "")),
            args=dict(p.get("args") or {}),
            agent=p.get("agent"),
            parent_id=p.get("parent_id"),
        )
        for p in parts
        if p.get("type") == "tool-call"
    ]


def _opens(call: ToolCall, gold: GoldSet) -> list[str]:
    if call.name in _SIMPLE_OPENS:
        kind, arg = _SIMPLE_OPENS[call.name]
        return [f"{kind}/{call.args.get(arg, '')}"]
    if call.name == "get_data_quality":
        return [f"data_quality/{str(call.args.get('country', '')).upper()}"]
    if call.name == "get_input_figures":
        return [r for r in gold.cards if r.startswith("inputs/")]
    return []


def opened_cards(calls: list[ToolCall], gold: GoldSet) -> list[str]:
    """Every card ref the calls opened, in order, repeats kept."""
    return [ref for call in calls for ref in _opens(call, gold)]


def card_batches(parts: list[dict[str, Any]]) -> list[int]:
    """Cards opened per run of consecutive tool calls of one agent, text breaking
    a run. A heuristic: stored parts carry no model-request index."""
    batches: list[int] = []
    count = 0
    agent: str | None = None
    for part in parts:
        kind = part.get("type")
        if kind == "tool-call":
            if part.get("agent") != agent and count:
                batches.append(count)
                count = 0
            agent = part.get("agent")
            if part.get("name") in _CARD_TOOLS:
                count += 1
        elif kind == "text":
            if count:
                batches.append(count)
            count = 0
    if count:
        batches.append(count)
    return batches


def parse_citations(text: str) -> list[Citation]:
    return [
        Citation(ref=f"{m.group(1)}/{m.group(2)}", anchor=m.group(3))
        for m in _CITATION_RE.finditer(text)
    ]


def anchor_matches(ref: str, cited: str) -> bool:
    """Whether a cited (possibly abbreviated) anchor is the exported one."""
    return ref.startswith(cited)


def _technology(token: str, gold: GoldSet) -> str:
    """The canonical token for an alias, per the exported taxonomy."""
    key = token.strip().lower()
    return gold.technologies.get(key, key).lower()


def _query_matches(query: RegistryQuery, call: ToolCall, gold: GoldSet) -> bool:
    args = call.args
    if call.name != _QUERY_POLICY or args.get("table") != query.table:
        return False
    if str(args.get("country", "")).upper() != query.country.upper():
        return False
    if query.year is not None and args.get("year") != query.year:
        return False
    if query.scenario is not None and args.get("scenario") != query.scenario:
        return False
    if query.technology is not None:
        got = args.get("technology")
        if not isinstance(got, str) or _technology(got, gold) != _technology(
            query.technology, gold
        ):
            return False
    return True


def _ghosts(citations: list[Citation], gold: GoldSet, opened: set[str]) -> list[str]:
    """Citations of a card never opened, unknown to the export, or with a wrong
    anchor."""
    out: list[str] = []
    for c in citations:
        exported = gold.cards.get(c.ref)
        bad = (
            c.ref not in opened
            or c.ref not in gold.cards
            or (
                c.anchor is not None
                and (exported is None or not anchor_matches(exported, c.anchor))
            )
        )
        label = c.ref if c.anchor is None else f"{c.ref}@{c.anchor}"
        if bad and label not in out:
            out.append(label)
    return out


def score_case(
    case: GoldCase,
    gold: GoldSet,
    parts: list[dict[str, Any]],
    answer: str,
    wall_seconds: float,
) -> RetrievalScore:
    calls = _tool_calls(parts)
    registry = case.kind.startswith("registry")
    must_not = [_norm(r) for r in case.must_not]
    if registry:
        policy = [c for c in calls if c.name == _QUERY_POLICY]
        hit = [
            c for c in policy if any(_query_matches(q, c, gold) for q in case.queries)
        ]
        matched = [
            q for q in case.queries if any(_query_matches(q, c, gold) for c in policy)
        ]
        missed = [f"{q.table}/{q.country}" for q in case.queries if q not in matched]
        recall = len(matched) / len(case.queries) if case.queries else 1.0
        precision = len(hit) / len(policy) if policy else None
        opened = [
            f"{_QUERY_POLICY}:{c.args.get('table')}/{c.args.get('country')}"
            for c in policy
        ]
        distinct = len(policy)
        must_not_hits: list[str] = []
    else:
        opened = opened_cards(calls, gold)
        seen = {_norm(r) for r in opened}
        wanted = {_norm(r) for r in case.cards}
        got = wanted & seen
        missed = [r for r in case.cards if _norm(r) not in seen]
        recall = len(got) / len(wanted) if wanted else 1.0
        precision = len(got) / len(seen) if seen else None
        distinct = len(seen)
        must_not_hits = [r for r in must_not if r in seen]
    citations = parse_citations(answer)
    cited = {c.ref for c in citations}
    uncited: list[str] = []
    if not registry:
        for fact in case.facts:
            ref = _norm(fact.card) if fact.card else None
            if ref and ref not in cited and ref not in uncited:
                uncited.append(ref)
    lowered = answer.lower()
    return RetrievalScore(
        case_id=case.id,
        case_kind=case.kind,
        tier=case.tier,
        opened=opened,
        recall=recall,
        precision=precision,
        must_not_hits=must_not_hits,
        enumerated=distinct > ENUMERATION_LIMIT,
        citations=citations,
        ghost_citations=_ghosts(
            citations, gold, {_norm(r) for r in opened_cards(calls, gold)}
        ),
        uncited_fact_cards=uncited,
        missing_units=[u for u in case.units if u.lower() not in lowered],
        tool_calls=len(calls),
        card_batches=card_batches(parts),
        wall_seconds=wall_seconds,
        missed_cards=missed,
    )


def expectations(score: RetrievalScore) -> list[ExpectationResult]:
    """The `cards` and `citations` layers as graded expectations."""
    # Imported here: outcome.py imports this module for `RetrievalScore`.
    from testbench.evals.outcome import ExpectationResult  # noqa: PLC0415

    problems: list[str] = []
    if score.recall < 1.0:
        problems.append(
            f"recall {score.recall:.2f}, missed " + ", ".join(score.missed_cards)
        )
    if score.must_not_hits:
        problems.append("opened must-not " + ", ".join(score.must_not_hits))
    if score.enumerated:
        problems.append("enumerated the cards")
    cards = ExpectationResult(
        name="cards",
        expected="every gold card opened, no must-not card, no enumeration",
        observed="; ".join(problems) or f"opened {len(score.opened)}",
        result="fail" if problems else "pass",
    )
    cite_problems: list[str] = []
    if score.ghost_citations:
        cite_problems.append("ghost " + ", ".join(score.ghost_citations))
    if score.uncited_fact_cards:
        cite_problems.append("uncited " + ", ".join(score.uncited_fact_cards))
    citations = ExpectationResult(
        name="citations",
        expected="no ghost citations, each fact's card cited",
        observed="; ".join(cite_problems) or f"{len(score.citations)} citations",
        result="fail" if cite_problems else "pass",
    )
    return [cards, citations]
