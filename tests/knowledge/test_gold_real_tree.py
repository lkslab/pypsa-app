"""The shipped gold cases validate against the shipped cards."""

from collections import Counter

import pytest

from knowledge import Knowledge, Model, default_root
from knowledge.gold_set import case_errors
from knowledge.policy import Policy, registry_root

MODELS: tuple[Model, ...] = ("pypsa-eur",)
MIN_CASES_PER_KIND = 6
MIN_MUST_NOT_CASES = 6
MIN_TRADE_OFF_CASES = 8
MIN_REGISTRY_CASES_PER_KIND = 5
TOTAL_CASES = range(55, 66)


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_has_no_case_errors(model: Model) -> None:
    handle = Knowledge.open(default_root(), model)
    assert handle is not None
    assert case_errors(handle) == []


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_has_no_case_errors_with_registry(model: Model) -> None:
    pytest.importorskip("policy_registry")
    handle = Knowledge.open(default_root(), model)
    assert handle is not None
    assert case_errors(handle, Policy.open(registry_root())) == []


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_seeds_each_card_kind(model: Model) -> None:
    handle = Knowledge.open(default_root(), model)
    assert handle is not None
    cases = handle.gold_cases()
    kinds = Counter(case.cards[0].split("/")[0] for case in cases if case.cards)
    for kind in ("topics", "carriers", "methods", "inputs", "data_quality"):
        assert kinds[kind] >= MIN_CASES_PER_KIND, kind
    assert sum(1 for case in cases if case.must_not) >= MIN_MUST_NOT_CASES


@pytest.mark.parametrize("model", MODELS)
def test_shipped_tree_seeds_trade_off_and_registry_kinds(model: Model) -> None:
    handle = Knowledge.open(default_root(), model)
    assert handle is not None
    cases = handle.gold_cases()
    kinds = Counter(case.kind for case in cases)
    assert kinds["trade-off"] >= MIN_TRADE_OFF_CASES
    assert kinds["registry-filter"] >= MIN_REGISTRY_CASES_PER_KIND
    assert kinds["registry-aggregate"] >= MIN_REGISTRY_CASES_PER_KIND
    assert len(cases) in TOTAL_CASES
