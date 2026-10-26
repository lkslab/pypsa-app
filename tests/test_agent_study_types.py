"""The study-type registry: the landing tiles and their lookups. A tile is
recorded on the session the chat was opened from and reaches no prompt."""

from pypsa_app.backend.agent.study_types import (
    IMPORT_NETWORK,
    PLAYGROUND,
    STUDY_TYPES,
    is_known_study_type,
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
