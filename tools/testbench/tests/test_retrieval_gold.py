from __future__ import annotations

from pathlib import Path

import pytest

from testbench.evals.retrieval.gold import GoldError, load_gold

APP_REPO = Path(__file__).resolve().parents[3]
FIXTURE = APP_REPO / "tests" / "fixtures" / "knowledge"


def test_loader_returns_the_fixture_export() -> None:
    gold = load_gold(APP_REPO, "pypsa-eur", FIXTURE)
    assert gold.model == "pypsa-eur"
    assert {c.id for c in gold.cases} >= {"alpha-lookup", "de-targets"}
    assert "topics/alpha" in gold.cards
    registry = next(c for c in gold.cases if c.id == "de-targets")
    assert registry.queries[0].year == 2030


def test_broken_root_raises_with_the_case_error_line(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    (root / "gold").mkdir(parents=True)
    (root / "topics").mkdir()
    (root / "gold" / "topics.yaml").write_text(
        "cases:\n- id: bad\n  model: pypsa-eur\n  kind: lookup\n  question: q\n"
        "  cards: [topics/nope]\n"
    )
    with pytest.raises(GoldError, match=r"gold/topics/bad: topics/nope"):
        load_gold(APP_REPO, "pypsa-eur", root)
