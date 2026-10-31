"""The chart presets against the pinned zygon-knowledge topics' `plots` ids."""

import pytest

from agent_contract import knowledge
from pypsa_app.backend.services.charts.presets import PRESETS
from pypsa_app.backend.settings import KNOWLEDGE_ROOT

pytestmark = pytest.mark.knowledge


def cited_ids() -> set[str]:
    return {
        plot.id
        for topic in knowledge.list_topics(KNOWLEDGE_ROOT)
        for section in topic.models
        for plot in section.plots
    }


@pytest.mark.xfail(
    strict=True,
    reason="#423: flow_map, network_map and region_map leave the topics "
    "with the next knowledge pin",
)
def test_every_cited_plot_id_is_a_preset() -> None:
    assert cited_ids() <= set(PRESETS)


def test_every_preset_is_cited_by_a_topic() -> None:
    assert set(PRESETS) <= cited_ids()
