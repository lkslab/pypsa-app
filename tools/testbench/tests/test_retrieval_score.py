from __future__ import annotations

from typing import Any

from testbench.evals.retrieval.gold import GoldCase, GoldFact, GoldSet, RegistryQuery
from testbench.evals.retrieval.score import (
    ENUMERATION_LIMIT,
    card_batches,
    expectations,
    score_case,
)

ANCHOR = "abc1234def"
GOLD = GoldSet(
    model="pypsa-eur",
    digest="d",
    cases=[],
    cards={
        "topics/a": ANCHOR,
        "topics/b": ANCHOR,
        "topics/c": ANCHOR,
        "topics/must-not": ANCHOR,
        "carriers/wind": ANCHOR,
        "carriers/generation_conversion/wind": ANCHOR,
        **{f"topics/x{i}": None for i in range(13)},
    },
)


def call(name: str, agent: str | None = None, **args: Any) -> dict[str, Any]:
    return {"type": "tool-call", "id": name, "name": name, "args": args, "agent": agent}


def text(value: str = "t") -> dict[str, Any]:
    return {"type": "text", "text": value}


def topic(topic_id: str) -> dict[str, Any]:
    return call("get_topic_card", topic_id=topic_id)


def case(**kw: Any) -> GoldCase:
    base: dict[str, Any] = {
        "id": "c",
        "model": "pypsa-eur",
        "kind": "lookup",
        "question": "q",
        "cards": ["topics/a", "topics/b", "topics/c"],
        "facts": [GoldFact(card="topics/a", section="s", claim="x")],
    }
    return GoldCase(**{**base, **kw})


def run(c: GoldCase, parts: list[dict[str, Any]], answer: str = "") -> Any:
    score = score_case(c, GOLD, parts, answer, 1.0)
    return score, {e.name: e for e in expectations(score)}


def test_right_cards_pass_both_layers() -> None:
    parts = [topic("a"), topic("b"), topic("c")]
    score, exp = run(case(), parts, f"See [topics/a@{ANCHOR[:7]}].")
    assert score.recall == 1.0
    assert score.precision == 1.0
    assert exp["cards"].result == "pass"
    assert exp["citations"].result == "pass"


def test_missed_card_fails_cards_naming_it() -> None:
    score, exp = run(case(), [topic("a"), topic("b")], "[topics/a]")
    assert round(score.recall, 2) == 0.67
    assert exp["cards"].result == "fail"
    assert "topics/c" in exp["cards"].observed


def test_thirteen_opens_fail_as_enumerated() -> None:
    parts = [topic(c) for c in "abc"] + [topic(f"x{i}") for i in range(10)]
    assert len(parts) > ENUMERATION_LIMIT
    score, exp = run(case(), parts, "[topics/a]")
    assert score.enumerated
    assert exp["cards"].result == "fail"


def test_must_not_hit_fails() -> None:
    parts = [topic("a"), topic("b"), topic("c"), topic("must-not")]
    score, exp = run(case(must_not=["topics/must-not"]), parts, "[topics/a]")
    assert score.must_not_hits == ["topics/must-not"]
    assert exp["cards"].result == "fail"


def test_ghost_card_and_stale_anchor_fail_citations() -> None:
    parts = [topic("a"), topic("b"), topic("c")]
    _, exp = run(case(), parts, "[topics/a] [topics/ghost]")
    assert exp["citations"].result == "fail"
    assert "topics/ghost" in exp["citations"].observed
    _, exp = run(case(), parts, "[topics/a@deadbee]")
    assert exp["citations"].result == "fail"
    assert "topics/a" in exp["citations"].observed


def test_citing_a_card_never_opened_is_a_ghost() -> None:
    parts = [topic("a"), topic("b"), topic("c")]
    score, exp = run(case(), parts, "[topics/a] [topics/must-not]")
    assert score.ghost_citations == ["topics/must-not"]
    assert exp["citations"].result == "fail"


def test_carrier_book_is_stripped_in_citations_and_opens() -> None:
    c = case(
        cards=["carriers/wind"],
        facts=[GoldFact(card="carriers/wind", key="k", claim="x")],
    )
    parts = [call("get_carrier", carrier_id="wind")]
    score, exp = run(c, parts, "[carriers/generation_conversion/wind]")
    assert score.recall == 1.0
    assert exp["citations"].result == "pass"


def test_uncited_fact_card_fails() -> None:
    parts = [topic("a"), topic("b"), topic("c")]
    score, exp = run(case(), parts, "[topics/b]")
    assert score.uncited_fact_cards == ["topics/a"]
    assert exp["citations"].result == "fail"


def test_registry_match_and_wrong_table() -> None:
    c = case(
        kind="registry-filter",
        cards=[],
        facts=[],
        queries=[RegistryQuery(table="targets", country="DE", year=2030)],
    )
    ok = call("query_policy", country="de", table="targets", year=2030)
    score, exp = run(c, [ok], "")
    assert score.recall == 1.0
    assert exp["cards"].result == "pass"
    assert exp["citations"].result == "pass"
    bad = call("query_policy", country="DE", table="measures", year=2030)
    _, exp = run(c, [bad], "")
    assert exp["cards"].result == "fail"


def test_registry_technology_alias_matches() -> None:
    c = case(
        kind="registry-filter",
        cards=[],
        facts=[],
        queries=[
            RegistryQuery(table="targets", country="DE", technology="wind_offshore")
        ],
    )
    gold = GOLD.model_copy(
        update={
            "technologies": {
                "wind_offshore": "wind_offshore",
                "offwind": "wind_offshore",
                "offshore wind": "wind_offshore",
                "wind_onshore": "wind_onshore",
            }
        }
    )
    for token in ("offwind", "Offshore Wind", "wind_offshore"):
        parts = [call("query_policy", country="DE", table="targets", technology=token)]
        score = score_case(c, gold, parts, "", 1.0)
        assert score.recall == 1.0, token
    parts = [
        call("query_policy", country="DE", table="targets", technology="wind_onshore")
    ]
    assert score_case(c, gold, parts, "", 1.0).recall == 0.0


def test_batches_split_by_text() -> None:
    parts = [topic("a"), topic("b"), text(), topic("c"), call("list_topics")]
    assert card_batches(parts) == [2, 1]
