"""Projections, the dicts the retrieval tools hand the model.

Pure functions over a root directory, so they run against the fixture tree.
What is worth pinning is the shape the model sees: the honest parts of a topic
first, one model section instead of a whole card, and retries that name the
next call instead of a path.
"""

from pathlib import Path

import pytest

from agent_contract.knowledge import KnowledgeError
from pypsa_app.backend.agent import projections
from pypsa_app.backend.agent.registry import RegistryError

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


# --- topics -----------------------------------------------------------------


def test_topic_rows_exclude_topics_without_a_section_for_the_model():
    eur = projections.topic_rows(FIXTURE_ROOT, "pypsa-eur")
    earth = projections.topic_rows(FIXTURE_ROOT, "pypsa-earth")

    assert [row["id"] for row in eur] == ["alpha"]
    assert eur[0]["title"] == "Onshore wind expansion"
    assert eur[0]["question"].startswith("How much onshore wind")
    assert set(eur[0]) == {"id", "title", "question"}
    assert [row["id"] for row in earth] == ["alpha", "beta"]


def test_topic_card_leads_with_approach_trade_offs_and_limitations():
    card = projections.topic_card(FIXTURE_ROOT, "pypsa-eur", "alpha")

    assert list(card)[:3] == ["approach", "trade_offs", "limitations"]
    assert list(card)[3:] == [
        "id",
        "title",
        "question",
        "when_to_use",
        "methods",
        "questions",
        "defaults",
        "plots",
        "version_anchor",
    ]
    assert card["methods"][0]["id"] == "flat"
    assert card["version_anchor"] == {"ref": "308c7397", "date": "2026-09-01"}
    for gone in ("coverage", "rank", "schema_version", "usable", "note"):
        assert gone not in card


def test_topic_card_is_the_requested_models_section():
    card = projections.topic_card(FIXTURE_ROOT, "pypsa-earth", "alpha")

    assert card["approach"].startswith("Onshore wind is built from")
    assert card["version_anchor"] is None


def test_topic_card_for_a_model_without_a_section_names_the_models_it_has():
    with pytest.raises(KnowledgeError) as exc:
        projections.topic_card(FIXTURE_ROOT, "pypsa-eur", "beta")

    assert "pypsa-earth" in str(exc.value)
    assert "Do not carry it over to pypsa-eur" in str(exc.value)


def test_topic_card_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma'"):
        projections.topic_card(FIXTURE_ROOT, "pypsa-eur", "gamma")


# --- carriers ---------------------------------------------------------------


def test_carrier_rows_group_by_book():
    rows = projections.carrier_rows(FIXTURE_ROOT, "pypsa-eur")

    assert rows == {
        "generation_conversion": [
            {"id": "hydro", "title": "Hydro reservoirs and pumped storage"},
            {"id": "wind", "title": "Onshore and offshore wind generators"},
        ],
        "demand": [{"id": "electricity-load", "title": "Electricity load"}],
    }


def test_carrier_rows_skip_carriers_the_model_lacks():
    rows = projections.carrier_rows(FIXTURE_ROOT, "pypsa-earth")

    assert [row["id"] for row in rows["generation_conversion"]] == ["wind"]
    assert rows["demand"] == []


def test_carrier_card_returns_only_the_requested_model_section():
    card = projections.carrier_card(FIXTURE_ROOT, "pypsa-eur", "wind")

    assert list(card) == [
        "id",
        "book",
        "title",
        "summary",
        "when_to_use",
        "section",
    ]
    assert card["book"] == "generation_conversion"
    assert "model" not in card["section"]
    assert card["section"]["levers"][0]["key"] == "renewable.onwind.capacity_per_sqkm"
    assert card["section"]["boundary"][0]["rung"] == "L1"
    assert "models" not in card


def test_carrier_card_without_a_section_names_the_models_it_has():
    with pytest.raises(KnowledgeError) as exc:
        projections.carrier_card(FIXTURE_ROOT, "pypsa-earth", "hydro")

    assert "carriers/hydro has no pypsa-earth section, it covers: pypsa-eur" in str(
        exc.value
    )
    assert "Do not carry it over to pypsa-earth" in str(exc.value)


def test_carrier_card_in_the_wrong_book_is_a_miss():
    with pytest.raises(KnowledgeError, match="call list_carriers"):
        projections.carrier_card(FIXTURE_ROOT, "pypsa-eur", "wind", "demand")


# --- methods ----------------------------------------------------------------


def test_method_card_carries_no_status_and_no_note():
    card = projections.method_card(FIXTURE_ROOT, "pypsa-eur", "flat")

    assert list(card) == [
        "id",
        "title",
        "family",
        "what",
        "when_to_use",
        "notes",
        "section",
    ]
    assert card["family"] == "comparison"
    assert card["notes"] == "Needs both networks solved with the same carriers."
    assert card["section"]["success_metric"][0]["name"] == "capacity-differs"
    assert "model" not in card["section"]


def test_method_card_reads_a_directory_spec():
    card = projections.method_card(FIXTURE_ROOT, "pypsa-eur", "dir")

    assert card["section"]["invalidates"] == ["solve_network"]


def test_method_card_without_a_section_for_the_model_stops_the_carry_over():
    with pytest.raises(KnowledgeError, match="Do not carry it over to pypsa-earth"):
        projections.method_card(FIXTURE_ROOT, "pypsa-earth", "dir")


def test_method_card_unknown_slug_points_at_the_topic_card():
    with pytest.raises(KnowledgeError, match="call get_topic_card"):
        projections.method_card(FIXTURE_ROOT, "pypsa-eur", "old")


# --- data quality -------------------------------------------------------------


def test_data_quality_card_accepts_a_lower_case_code():
    card = projections.data_quality_card(FIXTURE_ROOT, "pypsa-eur", "de")

    assert card["name"] == "Germany"
    assert card["families"]["demand-balances"] == {"grade": "B"}
    assert "build_evidence" not in card


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
def test_data_quality_card_rejects_non_iso2_codes(code: str):
    with pytest.raises(KnowledgeError, match="two-letter"):
        projections.data_quality_card(FIXTURE_ROOT, "pypsa-eur", code)


def test_data_quality_card_unknown_country_raises():
    with pytest.raises(KnowledgeError, match="IT"):
        projections.data_quality_card(FIXTURE_ROOT, "pypsa-eur", "it")


# --- policy -----------------------------------------------------------------


def test_policy_coverage_carries_the_verdicts_and_the_reading_note():
    result = projections.policy_coverage(FIXTURE_ROOT, " de ")

    assert result["country"] == "DE"
    assert result["coverage"]["targets"] == "complete"
    assert result["note"] == projections.COVERAGE_NOTE


def test_policy_rows_trim_to_the_model_facing_columns():
    result = projections.policy_rows(
        FIXTURE_ROOT,
        "DE",
        "targets",
        year=2030,
        technology="offshore",
        scenario=None,
    )

    assert result["technology"] == "wind_offshore"
    assert result["total"] == len(result["rows"]) == 1
    row = result["rows"][0]
    assert set(row) <= set(projections.MODEL_FACING_COLUMNS)
    assert "country" not in row
    assert all(value != "" for value in row.values())


def test_policy_rows_unknown_technology_lists_what_is_accepted():
    with pytest.raises(RegistryError, match="not a known technology"):
        projections.policy_rows(
            FIXTURE_ROOT, "DE", "targets", year=None, technology="warp", scenario=None
        )
