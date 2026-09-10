"""Knowledge resolver, contracted against a mini knowledge tree.

The resolver is a pure seam, a root directory in and parsed dicts out. The
fixture tree under tests/fixtures/knowledge mirrors the shapes the knowledge
base uses (cards with one section per model, flat and directory methods),
small enough to read in one screen.
"""

from pathlib import Path

import pytest

from agent.knowledge import (
    KnowledgeError,
    list_topics,
    load_country,
    load_method,
    load_recipe,
    load_topic,
    model_section,
    topic_index,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


# --- topics -----------------------------------------------------------------


def test_list_topics_lists_only_cards_with_a_section_for_the_model():
    eur = list_topics(FIXTURE_ROOT, "pypsa-eur")
    earth = list_topics(FIXTURE_ROOT, "pypsa-earth")

    assert [t["id"] for t in eur] == ["alpha"]
    assert list(eur[0]) == ["id", "title", "coverage", "question"]
    assert eur[0]["coverage"] == "ready"
    assert eur[0]["question"].startswith("How much onshore wind")
    assert [(t["id"], t["coverage"]) for t in earth] == [("beta", "partial")]


def test_topic_index_lists_every_card_with_coverage_per_model():
    rows = topic_index(FIXTURE_ROOT)

    assert [r["id"] for r in rows] == ["alpha", "beta"]
    assert rows[0]["coverage"] == {"pypsa-eur": "ready"}
    assert rows[1]["coverage"] == {"pypsa-earth": "partial"}


def test_load_topic_resolves_card_with_its_model_sections():
    topic = load_topic(FIXTURE_ROOT, "alpha")

    assert "schema_version" not in topic
    section = model_section(topic, "pypsa-eur")
    assert section["version_anchor"]["ref"] == "308c7397"
    assert section["recipes"] == {"generation_conversion": ["wind"], "demand": []}


def test_load_topic_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma'"):
        load_topic(FIXTURE_ROOT, "gamma")


def test_load_topic_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, "../topics/alpha")


def test_load_topic_rejects_absolute_slug(tmp_path):
    (tmp_path / "evil.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, str(tmp_path / "evil"))


# --- recipes ----------------------------------------------------------------


def test_load_recipe_finds_the_shared_card():
    recipe = load_recipe(FIXTURE_ROOT, "generation_conversion", "wind")

    assert recipe["id"] == "wind"
    assert [entry["model"] for entry in recipe["models"]] == [
        "pypsa-eur",
        "pypsa-earth",
    ]


def test_load_recipe_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="solar"):
        load_recipe(FIXTURE_ROOT, "generation_conversion", "solar")


def test_model_section_picks_the_matching_entry():
    recipe = load_recipe(FIXTURE_ROOT, "generation_conversion", "wind")

    assert model_section(recipe, "pypsa-earth")["carriers"] == ["onwind", "offwind"]
    assert "offwind-dc" in model_section(recipe, "pypsa-eur")["carriers"]


def test_model_section_missing_model_raises_with_the_document_id():
    doc = {"id": "wind", "models": [{"model": "pypsa-eur"}]}

    with pytest.raises(KnowledgeError, match="wind has no pypsa-earth section"):
        model_section(doc, "pypsa-earth")


# --- methods ----------------------------------------------------------------


def test_load_method_resolves_flat_file():
    method = load_method(FIXTURE_ROOT, "flat")

    assert "status" not in method
    assert method["family"] == "comparison"


def test_load_method_resolves_directory_spec():
    method = load_method(FIXTURE_ROOT, "dir")

    assert "status" not in method
    assert method["title"] == "Curtailment share by carrier"


def test_load_method_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No method 'nope'"):
        load_method(FIXTURE_ROOT, "nope")


def test_load_method_rejects_absolute_slug(tmp_path):
    """An absolute slug must not turn `<slug>/spec.yaml` into an arbitrary read."""
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "spec.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError):
        load_method(FIXTURE_ROOT, str(tmp_path / "evil"))


# --- countries --------------------------------------------------------------


def test_load_country_upper_cases_the_iso2():
    assert load_country(FIXTURE_ROOT, "pypsa-eur", "de")["name"] == "Germany"
    assert load_country(FIXTURE_ROOT, "pypsa-eur", "DE")["scorecard"]["hydro"] == "fair"


def test_load_country_unknown_raises():
    with pytest.raises(KnowledgeError, match="FR"):
        load_country(FIXTURE_ROOT, "pypsa-eur", "fr")


# --- installation -----------------------------------------------------------


def test_missing_topics_raise_the_installation_error(tmp_path):
    with pytest.raises(KnowledgeError, match="missing from this installation"):
        list_topics(tmp_path, "pypsa-eur")
