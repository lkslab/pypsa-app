"""Gold cases load from the knowledge tree and enforce the case format."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from knowledge import GoldCase, GoldFact, KnowledgeError, Registry
from knowledge.schema import SCHEMA_DIR, frontmatter_schemas
from tests.support.knowledge import fixture_knowledge


def test_fixture_cases_load_the_models_and_the_general_gold() -> None:
    ids = [case.id for case in fixture_knowledge().gold_cases()]
    assert ids == ["alpha-lookup", "de-targets", "wind-concept", "wind-levers"]


def test_a_handle_without_a_model_reads_only_the_general_gold() -> None:
    ids = [case.id for case in fixture_knowledge(None).gold_cases()]
    assert ids == ["wind-concept"]


def test_no_gold_dir_gives_no_cases(tmp_path: Path) -> None:
    handle = Registry.open(tmp_path).knowledge(None)
    assert handle.gold_cases() == []


def test_registry_case_with_cards_fails_naming_its_file(tmp_path: Path) -> None:
    (tmp_path / "general" / "gold").mkdir(parents=True)
    (tmp_path / "general" / "gold" / "topics.yaml").write_text(
        "cases:\n"
        "  - id: bad\n    kind: registry-filter\n"
        "    question: q\n    cards: [topics/alpha]\n"
        "    queries: [{table: targets, country: DE}]\n"
    )
    handle = Registry.open(tmp_path).knowledge(None)
    with pytest.raises(KnowledgeError, match=r"gold/topics\.yaml"):
        handle.gold_cases()


def test_a_case_with_a_model_key_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldCase.model_validate(
            {
                "id": "x",
                "model": "m",
                "kind": "lookup",
                "question": "q",
                "cards": ["a/b"],
            }
        )


def test_a_fact_with_an_anchor_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldFact.model_validate(
            {"card": "topics/alpha", "section": "Approach", "anchor": "x", "claim": "c"}
        )


def test_fact_with_section_and_key_fails() -> None:
    with pytest.raises(ValidationError):
        GoldCase(
            id="x",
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
            kind="lookup",
            question="q",
            cards=["topics/alpha"],
            facts=[GoldFact(card="topics/beta", section="Approach", claim="c")],
        )


def test_card_kind_needs_a_card_and_no_queries() -> None:
    with pytest.raises(ValidationError):
        GoldCase(id="x", kind="lookup", question="q")


def test_committed_schemas_include_gold() -> None:
    path = SCHEMA_DIR / "gold.schema.json"
    assert path.exists()
    assert "gold" in frontmatter_schemas()
