"""The decision a turn asks the figure ranker for (`agent/figures.py`)."""

from __future__ import annotations

from pypsa_app.backend.agent.figures import turn_request
from tests.helpers.agent import make_turn


def test_nothing_to_draw_asks_nothing() -> None:
    assert turn_request(make_turn(figures_possible=False)) is None


def test_a_plain_turn_weighs_results_and_inputs() -> None:
    request = turn_request(make_turn(figures_possible=True))
    assert request is not None
    assert request.mode == "turn"
    assert request.with_inputs


def test_a_finished_run_weighs_its_results_only() -> None:
    request = turn_request(
        make_turn(
            figures_possible=True,
            event_run_ids=("r1",),
            event_networks=("networks/a.record",),
            figures_trigger="countries",
        )
    )
    assert request is not None
    assert request.mode == "event"
    assert not request.with_inputs
    assert request.networks == ("networks/a.record",)


def test_settled_countries_weigh_the_input_plots_alone() -> None:
    request = turn_request(
        make_turn(
            figures_possible=True,
            figures_trigger="countries",
            figures_countries=("ES", "PT"),
        )
    )
    assert request is not None
    assert request.mode == "event"
    assert request.networks == ()
    assert request.with_inputs
    assert request.trigger is not None
    assert "ES, PT" in request.trigger


def test_a_settled_scope_weighs_the_input_plots_alone() -> None:
    request = turn_request(
        make_turn(
            figures_possible=True,
            figures_trigger="scope",
            figures_countries=("DE",),
        )
    )
    assert request is not None
    assert request.mode == "event"
    assert request.networks == ()
    assert request.with_inputs
    assert request.trigger is not None
    assert "scope is settled" in request.trigger
