"""Gold cases load from the knowledge tree and enforce the case format."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from knowledge import GoldCase, GoldFact, Knowledge, KnowledgeError
from knowledge.schema import SCHEMA_DIR, frontmatter_schemas
from tests.support.knowledge import fixture_knowledge


def test_fixture_cases_load_for_pypsa_eur() -> None:
    ids = [case.id for case in fixture_knowledge("pypsa-eur").gold_cases()]
    assert ids == ["alpha-lookup", "de-targets", "wind-levers"]


def test_cases_for_another_model_drop_out() -> None:
    ids = [case.id for case in fixture_knowledge("pypsa-earth").gold_cases()]
    assert ids == ["alpha-earth"]


def test_no_gold_dir_gives_no_cases(tmp_path: Path) -> None:
    (tmp_path / "topics").mkdir()
    handle = Knowledge.open(tmp_path, "pypsa-eur")
    assert handle is not None
    assert handle.gold_cases() == []


def test_registry_case_with_cards_fails_naming_its_file(tmp_path: Path) -> None:
    (tmp_path / "topics").mkdir()
    (tmp_path / "gold").mkdir()
    (tmp_path / "gold" / "topics.yaml").write_text(
        "cases:\n"
        "  - id: bad\n    model: pypsa-eur\n    kind: registry-filter\n"
        "    question: q\n    cards: [topics/alpha]\n"
        "    queries: [{table: targets, country: DE}]\n"
    )
    handle = Knowledge.open(tmp_path, "pypsa-eur")
    assert handle is not None
    with pytest.raises(KnowledgeError, match=r"gold/topics\.yaml"):
        handle.gold_cases()


def test_fact_with_section_and_key_fails() -> None:
    with pytest.raises(ValidationError):
        GoldCase(
            id="x",
            model="pypsa-eur",
            kind="lookup",
            question="q",
            cards=["topics/alpha"],
            facts=[
                GoldFact(card="topics/alpha", section="Approach", key="k", claim="c")
            ],
        )


def test_fact_card_must_be_among_the_cases_cards() -> None:
    with pytest.raises(ValidationError):
        GoldCase(
            id="x",
            model="pypsa-eur",
            kind="lookup",
            question="q",
            cards=["topics/alpha"],
            facts=[GoldFact(card="topics/beta", section="Approach", claim="c")],
        )


def test_card_kind_needs_a_card_and_no_queries() -> None:
    with pytest.raises(ValidationError):
        GoldCase(id="x", model="pypsa-eur", kind="lookup", question="q")


def test_committed_schemas_include_gold() -> None:
    path = SCHEMA_DIR / "gold.schema.json"
    assert path.exists()
    assert "gold" in frontmatter_schemas()
