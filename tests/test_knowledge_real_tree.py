"""The loader against the pinned zygon-knowledge submodule.

The fixture tree proves the loader's shapes, this proves the real cards still
fit them: a pin bump that adds a field the models reject, or drops one they
need, fails here before it ships. Skipped when the submodule is not fetched,
and a failure instead under REQUIRE_KNOWLEDGE_TESTS=1 (see tests/conftest.py).
"""

from typing import get_args

import pytest

from agent_contract import knowledge
from agent_contract.knowledge import Model
from pypsa_app.backend.agent import registry
from pypsa_app.backend.agent.study_types import STUDY_TYPES
from pypsa_app.backend.settings import KNOWLEDGE_ROOT

pytestmark = pytest.mark.knowledge

MODELS: tuple[Model, ...] = get_args(Model)


def test_every_topic_parses_with_a_section():
    topics = knowledge.list_topics(KNOWLEDGE_ROOT)

    assert topics
    assert all(topic.models for topic in topics)


def test_every_topic_tile_has_a_card():
    """The landing tiles are static (`agent.study_types`); the cards they stand
    for ship with the tree, so a tile without a card is a pin that lags."""
    ids = {topic.id for topic in knowledge.list_topics(KNOWLEDGE_ROOT)}
    tiles = {t.topic for t in STUDY_TYPES.values() if t.topic is not None}

    assert tiles <= ids, sorted(tiles - ids)


def test_every_carrier_parses_with_a_section_and_ladder():
    carriers = knowledge.list_carriers(KNOWLEDGE_ROOT)

    assert {carrier.book for carrier in carriers} == set(knowledge.CARRIER_BOOKS)
    for carrier in carriers:
        assert carrier.models, carrier.id
        for section in carrier.models:
            assert section.boundary, carrier.id


def test_every_method_parses_with_a_section():
    methods = knowledge.list_methods(KNOWLEDGE_ROOT)

    assert methods
    assert all(method.models for method in methods)


@pytest.mark.parametrize("model", MODELS)
def test_every_country_scorecard_parses(model: Model):
    assert knowledge.list_data_quality(KNOWLEDGE_ROOT, model)


def test_policy_registry_reads_from_the_policy_tree():
    verdicts = registry.coverage(KNOWLEDGE_ROOT, "DE")

    assert set(verdicts) == set(registry.TABLES)
