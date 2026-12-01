"""The chart presets against the shipped topics' `plots` ids."""

import pytest

from knowledge import Registry, default_root
from pypsa_app.backend.services.charts.presets import PRESETS


def cited_ids() -> set[str]:
    registry = Registry.open(default_root())
    return {
        plot.id
        for model in registry.ids()
        for topic in registry.knowledge(model).topics()
        if topic.section is not None
        for plot in topic.section.plots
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
