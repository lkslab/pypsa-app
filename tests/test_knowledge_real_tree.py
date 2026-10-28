"""The loader against the pinned zygon-knowledge submodule.

The fixture tree proves the loader's shapes, this proves the real cards still
fit them: a pin bump that adds a field the models reject, or drops one they
need, fails here before it ships. It also pins the app's vocabulary literals
(carrier books, `Model`, rungs) and each profile's `pinned_ref` to the cards.
Skipped when the submodule is not fetched,
and a failure instead under REQUIRE_KNOWLEDGE_TESTS=1 (see tests/conftest.py).
"""

from typing import get_args

import pytest

from agent_contract import knowledge
from agent_contract.knowledge import Model, Rung
from pypsa_app.backend.agent import registry
from pypsa_app.backend.settings import KNOWLEDGE_ROOT
from pypsa_app.backend.workflows.profile import PROFILES

pytestmark = pytest.mark.knowledge

MODELS: tuple[Model, ...] = get_args(Model)


def test_every_topic_parses_with_a_section():
    topics = knowledge.list_topics(KNOWLEDGE_ROOT)

    assert topics
    assert all(topic.models for topic in topics)


def test_every_carrier_parses_with_a_section_and_ladder():
    carriers = knowledge.list_carriers(KNOWLEDGE_ROOT)

    assert {carrier.book for carrier in carriers} == set(knowledge.CARRIER_BOOKS)
    for carrier in carriers:
        assert carrier.models, carrier.id
        for section in carrier.models:
            assert section.boundary, carrier.id


def test_carrier_vocabulary_and_anchors_match_the_app():
    anchors = {
        p.knowledge_model: p.pinned_ref for p in PROFILES.values() if p.knowledge_model
    }
    books = set(knowledge.CARRIER_BOOKS)
    models = set(get_args(Model))
    rungs = set(get_args(Rung))

    problems: list[str] = []
    for carrier in knowledge.list_carriers(KNOWLEDGE_ROOT):
        card = f"carriers/{carrier.book}/{carrier.id}"
        if carrier.book not in books:
            problems.append(f"{card}: book is not in CARRIER_BOOKS")
        for section in carrier.models:
            where = f"{card} ({section.model})"
            if section.model not in models:
                problems.append(f"{where}: model is not in Model")
            problems.extend(
                f"{where}: rung {rung.rung} of {rung.variant} is not in Rung"
                for rung in section.boundary
                if rung.rung not in rungs
            )
            pinned = anchors.get(section.model)
            if pinned is not None and section.version_anchor.ref != pinned:
                problems.append(
                    f"{where}: version_anchor {section.version_anchor.ref} "
                    f"!= profile pinned_ref {pinned}"
                )

    assert not problems, "\n".join(problems)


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
