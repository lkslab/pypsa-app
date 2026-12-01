"""The shipped gold cases validate against the shipped cards."""

from collections import Counter

import pytest

from knowledge import Registry, default_root
from knowledge.gold_set import case_errors
from knowledge.policy import Policy, registry_root
from tests.support.knowledge import real_knowledge

MODELS = Registry.open(default_root()).ids()
MIN_CASES_PER_KIND = 6
MIN_MUST_NOT_CASES = 6
MIN_TRADE_OFF_CASES = 8
MIN_REGISTRY_CASES_PER_KIND = 5
TOTAL_CASES = range(55, 66)


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_has_no_case_errors(model: str) -> None:
    handle = real_knowledge(model)
    assert case_errors(handle) == []


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_has_no_case_errors_with_registry(model: str) -> None:
    pytest.importorskip("policy_registry")
    handle = real_knowledge(model)
    assert case_errors(handle, Policy.open(registry_root())) == []


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_seeds_each_card_kind(model: str) -> None:
    handle = real_knowledge(model)
    cases = handle.gold_cases()
    kinds = Counter(case.cards[0].split("/")[0] for case in cases if case.cards)
    for kind in ("topics", "carriers", "methods", "inputs", "data_quality"):
        assert kinds[kind] >= MIN_CASES_PER_KIND, kind
    assert sum(1 for case in cases if case.must_not) >= MIN_MUST_NOT_CASES


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_seeds_trade_off_and_registry_kinds(model: str) -> None:
    handle = real_knowledge(model)
    cases = handle.gold_cases()
    kinds = Counter(case.kind for case in cases)
    assert kinds["trade-off"] >= MIN_TRADE_OFF_CASES
    assert kinds["registry-filter"] >= MIN_REGISTRY_CASES_PER_KIND
    assert kinds["registry-aggregate"] >= MIN_REGISTRY_CASES_PER_KIND
    assert len(cases) in TOTAL_CASES
