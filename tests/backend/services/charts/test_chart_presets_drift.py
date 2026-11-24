"""The chart presets against the pinned zygon-knowledge topics' `plots` ids."""

import pytest

from knowledge import MODELS, Knowledge
from pypsa_app.backend.services.charts.presets import PRESETS
from pypsa_app.backend.settings import KNOWLEDGE_ROOT

pytestmark = pytest.mark.knowledge


def cited_ids() -> set[str]:
    return {
        plot.id
        for model in MODELS
        if (handle := Knowledge.open(KNOWLEDGE_ROOT, model))
        for topic in handle.topics()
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
    # the prompt reaches compare presets by name; topics do not cite them
    cited = {i for i, p in PRESETS.items() if p.source != "compare"}
    assert cited <= cited_ids()
