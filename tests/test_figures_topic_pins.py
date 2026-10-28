"""A topic card may pin a plot's query: the pin reads out of the card, and
a field the pin fixes is not asked of the decision model."""

from __future__ import annotations

from typing import Any, cast

from pypsa_app.backend.services.agent.figures.candidates import (
    Candidate,
    TopicPin,
)
from pypsa_app.backend.services.agent.figures.choices import read_choices
from pypsa_app.backend.services.agent.figures.context import _section_plot_ids


class _Section:
    def __init__(self, plots: list[dict[str, Any]]) -> None:
        self.plots = plots


class _Card:
    def __init__(self, plots: list[dict[str, Any]]) -> None:
        self._section = _Section(plots)

    def section(self, model: str) -> _Section:
        if model != "pypsa-eur":
            msg = "no section"
            raise ValueError(msg)
        return self._section


def test_a_plot_entry_with_a_query_reads_as_a_pin() -> None:
    card = _Card(
        [
            {"id": "industrial_sites", "role": "where industry stands"},
            {"id": "technology_costs", "query": {"family": "industry_steam"}},
            {"id": "technology_costs", "query": {}},
            {"role": "no id"},
        ]
    )
    assert _section_plot_ids(card, "pypsa-eur") == [
        "industrial_sites",
        TopicPin("technology_costs", {"family": "industry_steam"}),
        "technology_costs",
    ]
    assert _section_plot_ids(card, "pypsa-earth") == []


def _candidate(query: dict[str, Any] | None) -> Candidate:
    return Candidate(
        row_id="inputs/planned/s#i16-technology-costs",
        slug="i16-technology-costs",
        name="Technology costs",
        scope_id="s",
        scope_name="Planned run",
        role="",
        fingerprint=None,
        alias="f1",
        prior=0.75,
        novelty=1.0,
        stage_fit=1.0,
        inputs_open=0.0,
        cached=False,
        family="inputs",
        scope_kind="planned",
        query=query,
    )


def test_a_pinned_field_is_not_asked_of_the_decision_model() -> None:
    project = cast("Any", None)  # an input plot's choices read no project
    (open_,) = read_choices(project, [_candidate(None)]).values()
    assert "industry_steam" in open_["family"]
    assert read_choices(project, [_candidate({"family": "industry_steam"})]) == {}
