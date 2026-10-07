"""The study-type registry: the landing tiles, lookups and the prompt block."""

import httpx

from agent.deps import TurnDeps
from agent.prompt import instruction_blocks
from agent.study_types import (
    IMPORT_NETWORK,
    PLAYGROUND,
    STUDY_TYPES,
    is_known_study_type,
    study_type_text,
)

TILE_ORDER = [
    "capacity-expansion",
    "transmission-planning",
    "storage-dispatch",
    "clean-procurement",
    "locational-electricity-markets",
    "marginal-price-prediction",
    "asset-cost-benefit",
    "hydrogen-grid",
    "municipal-heat",
    "industrial-decarbonisation",
    "e-fuels",
    "carbon-management",
    "transport-electrification",
    "security-of-supply",
    IMPORT_NETWORK,
    PLAYGROUND,
]


def test_registry_holds_the_sixteen_tiles_in_order() -> None:
    assert list(STUDY_TYPES) == TILE_ORDER


def test_topic_tiles_name_their_own_card_and_the_intent_tiles_none() -> None:
    for study_type in STUDY_TYPES.values():
        if study_type.id in (IMPORT_NETWORK, PLAYGROUND):
            assert study_type.topic is None
        else:
            assert study_type.topic == study_type.id


def test_is_known_study_type() -> None:
    assert is_known_study_type("capacity-expansion") is True
    assert is_known_study_type(IMPORT_NETWORK) is True
    assert is_known_study_type("nope") is False


def test_study_type_text_names_the_tile_and_the_topic_id() -> None:
    text = study_type_text("capacity-expansion")

    assert "'Capacity expansion' tile" in text
    assert "topic_id='capacity-expansion'" in text
    assert "scope_question" in text
    assert text.endswith("\n")


def test_import_text_points_at_the_import_button_then_the_plots() -> None:
    text = study_type_text(IMPORT_NETWORK)

    assert "'Import own network' tile" in text
    assert "Import network" in text
    assert "network plots" in text
    assert "topic_id" not in text


def test_playground_text_names_the_tile_and_no_topic_or_import_button() -> None:
    text = study_type_text(PLAYGROUND)

    assert "'PyPSA playground' tile" in text
    assert "`playground` skill" in text
    assert "topic_id" not in text
    assert "Import network" not in text


def test_study_type_text_of_none_or_unknown_is_empty() -> None:
    assert study_type_text(None) == ""
    assert study_type_text("nope") == ""


def test_the_turn_carries_the_tile_it_was_opened_from() -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=httpx.AsyncClient(),
        study_type="storage-dispatch",
    )

    assert study_type_text("storage-dispatch") in instruction_blocks(deps)
    deps.study_type = None
    assert not any("tile" in block for block in instruction_blocks(deps))
