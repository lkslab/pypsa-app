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
    carrier_index,
    list_carriers,
    list_countries,
    list_topics,
    load_carrier,
    load_country,
    load_method,
    load_topic,
    locate_carrier,
    model_section,
    topic_index,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


# --- topics -----------------------------------------------------------------


def test_list_topics_lists_only_cards_with_a_section_for_the_model():
    eur = list_topics(FIXTURE_ROOT, "pypsa-eur")
    earth = list_topics(FIXTURE_ROOT, "pypsa-earth")

    assert [t["id"] for t in eur] == ["alpha"]
    assert list(eur[0]) == ["id", "title", "question"]
    assert eur[0]["question"].startswith("How much onshore wind")
    assert [t["id"] for t in earth] == ["beta"]


def test_topic_index_lists_every_card_with_its_models():
    rows = topic_index(FIXTURE_ROOT)

    assert [r["id"] for r in rows] == ["alpha", "beta"]
    assert rows[0]["models"] == ["pypsa-eur"]
    assert rows[1]["models"] == ["pypsa-earth"]


def test_load_topic_resolves_card_with_its_model_sections():
    topic = load_topic(FIXTURE_ROOT, "alpha")

    assert "schema_version" not in topic
    section = model_section(topic, "pypsa-eur")
    assert section["version_anchor"]["ref"] == "308c7397"
    assert "recipes" not in section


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


# --- carriers ---------------------------------------------------------------


def test_load_carrier_finds_the_shared_card():
    card = load_carrier(FIXTURE_ROOT, "wind", "generation_conversion")

    assert card["id"] == "wind"
    assert [entry["model"] for entry in card["models"]] == [
        "pypsa-eur",
        "pypsa-earth",
    ]


def test_locate_carrier_finds_the_book_when_none_is_given():
    doc, path = locate_carrier(FIXTURE_ROOT, "load")

    assert doc["id"] == "load"
    assert path.parent.name == "demand"


def test_load_carrier_wrong_book_is_a_miss():
    with pytest.raises(KnowledgeError, match="'load' in generation_conversion"):
        load_carrier(FIXTURE_ROOT, "load", "generation_conversion")


def test_load_carrier_unknown_slug_points_at_the_list():
    with pytest.raises(KnowledgeError, match="No carrier card 'solar'") as info:
        load_carrier(FIXTURE_ROOT, "solar")

    assert "list_carriers" in str(info.value)
    assert "get_topic_card" not in str(info.value)


def test_load_carrier_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        load_carrier(FIXTURE_ROOT, "../topics/alpha")


def test_carrier_index_lists_every_card_with_its_models():
    rows = carrier_index(FIXTURE_ROOT)

    assert [(row["book"], row["id"]) for row in rows] == [
        ("demand", "load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]
    assert rows[0]["models"] == ["pypsa-eur", "pypsa-earth"]
    assert rows[1]["models"] == ["pypsa-eur"]
    assert "\n" not in rows[0]["summary"]


def test_list_carriers_groups_by_book_and_filters_by_model():
    eur = list_carriers(FIXTURE_ROOT, "pypsa-eur")
    earth = list_carriers(FIXTURE_ROOT, "pypsa-earth")

    assert list(eur) == ["generation_conversion", "demand"]
    assert [row["id"] for row in eur["generation_conversion"]] == ["hydro", "wind"]
    assert eur["demand"] == [{"id": "load", "title": "Electricity load"}]
    assert [row["id"] for row in earth["generation_conversion"]] == ["wind"]
    assert list(eur["demand"][0]) == ["id", "title"]


def test_model_section_picks_the_matching_entry():
    card = load_carrier(FIXTURE_ROOT, "wind", "generation_conversion")

    assert model_section(card, "pypsa-earth")["carriers"] == ["onwind", "offwind"]
    assert "offwind-dc" in model_section(card, "pypsa-eur")["carriers"]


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
    card = load_country(FIXTURE_ROOT, "pypsa-eur", "de")
    assert card["name"] == "Germany"
    assert card["families"]["grid"]["grade"] == "C"


def test_load_country_unknown_raises():
    with pytest.raises(KnowledgeError, match="ZZ"):
        load_country(FIXTURE_ROOT, "pypsa-eur", "zz")


def test_list_countries_is_the_sorted_card_set():
    assert list_countries(FIXTURE_ROOT, "pypsa-eur") == ["DE", "FR"]
    assert list_countries(FIXTURE_ROOT, "pypsa-earth") == []


# --- installation -----------------------------------------------------------


def test_missing_topics_raise_the_installation_error(tmp_path):
    with pytest.raises(KnowledgeError, match="missing from this installation"):
        list_topics(tmp_path, "pypsa-eur")
