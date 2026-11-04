"""Layer 0: which ledger rows become candidates, in what order, with which
features."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.agent.figures.candidates import (
    MAX_CANDIDATES,
    NOVELTY_OLDER,
    PLOT_SPEC_KEYS,
    PRIOR_FIRST_LOOK,
    PRIOR_INPUT_FIRST,
    PRIOR_REST,
    PRIOR_TOPIC,
    STAGE_FIT_BROUGHT,
    STAGE_FIT_INPUTS,
    TOPIC_PLOT_SLUGS,
    TURN_NETWORKS,
    TURN_RESULTS_FLOOR,
    Candidate,
    CandidateInput,
    TopicPin,
    build_candidates,
    inputs_open,
    topic_pins,
    topic_slugs,
)
from pypsa_app.backend.services.charts.board import fingerprint
from pypsa_app.backend.services.charts.catalogue import PLOTS
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.catalogue import (
    INPUT_PLOTS,
    input_definition,
    input_plot,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.gate import Mode

SLUGS = [p.slug for p in PLOTS]
INPUT_SLUGS = [p.slug for p in INPUT_PLOTS]


def _row(
    slug: str,
    network: str = "runs/a/elec.nc",
    *,
    run_id: str | None = "run-a",
    solved: bool = True,
    fingerprint: str | None = None,
    cached: bool = False,
) -> CandidateInput:
    plot = next(p for p in PLOTS if p.slug == slug)
    return CandidateInput(
        row_id=f"{network}#{slug}",
        slug=slug,
        name=plot.name,
        scope_id=network,
        scope_name=network.rsplit("/", 1)[-1],
        run_id=run_id,
        solved=solved,
        role=plot.role,
        fingerprint=fingerprint or f"fp:{network}:{slug}",
        version="v1",
        cached=cached,
    )


def _build(
    inputs: Sequence[CandidateInput],
    *,
    mode: Mode = "turn",
    board_fingerprints: set[str] | None = None,
    board_slugs_older: set[str] | None = None,
    topic: str | None = None,
    topic_plot_ids: Sequence[str | TopicPin] = (),
    stage: Stage = "post-oracle",
    specs_text: str | None = None,
    networks: Sequence[str] | None = None,
    with_inputs: bool = True,
    cap: int = MAX_CANDIDATES,
) -> list[Candidate]:
    return build_candidates(
        inputs,
        mode=mode,
        board_fingerprints=board_fingerprints or set(),
        board_slugs_older=board_slugs_older or set(),
        topic=topic,
        topic_plot_ids=topic_plot_ids,
        stage=stage,
        specs_text=specs_text,
        networks=networks,
        with_inputs=with_inputs,
        cap=cap,
    )


ALL = [_row(slug) for slug in SLUGS]

SPECS = """
schema_version: 1
keys:
  planning_horizons: {value: [2030]}
  scenarios: {value: null}
  temporal_resolution: {value: 3h}
"""


def test_topic_card_plots_lead_then_first_look_then_catalogue_order() -> None:
    candidates = _build(
        ALL,
        topic="storage-dispatch",
        topic_plot_ids=("dispatch_weeks", "price_duration"),
    )
    slugs = [c.slug for c in candidates]
    assert slugs[:3] == [
        "04-energy-balance-week",
        "12-storage-dispatch",
        "09-price-duration-curve",
    ]
    assert [c.prior for c in candidates[:3]] == [PRIOR_TOPIC] * 3
    assert slugs[3:7] == [
        "02-annual-energy-flows",
        "05-energy-balance-horizon",
        "06-cost-treemap",
        "13-generator-dispatch",
    ]
    assert {c.prior for c in candidates[3:7]} == {PRIOR_FIRST_LOOK}
    rest = candidates[7:]
    assert [c.slug for c in rest] == [s for s in SLUGS if s not in slugs[:7]]
    assert {c.prior for c in rest} == {PRIOR_REST}
    assert [c.alias for c in candidates] == [f"f{i}" for i in range(1, len(SLUGS) + 1)]


def test_topic_plots_count_only_with_a_topic() -> None:
    candidates = _build(ALL, topic=None, topic_plot_ids=("dispatch_weeks",))
    assert candidates[0].slug == "02-annual-energy-flows"
    assert all(c.prior < PRIOR_TOPIC for c in candidates)


def test_topic_slugs_resolve_card_ids_once_and_skip_unknown_ones() -> None:
    assert topic_slugs(
        ("price_duration", "price_heatmap", "unknown", "network_map")
    ) == ["09-price-duration-curve", "14-capacity-by-region", "i06-transmission-grid"]
    every = {*SLUGS, *INPUT_SLUGS}
    assert all(s in every for slugs in TOPIC_PLOT_SLUGS.values() for s in slugs)


def test_board_fingerprints_drop_duplicates_and_older_slugs_halve_novelty() -> None:
    sankey = _row("02-annual-energy-flows", fingerprint="fp-sankey")
    treemap = _row("06-cost-treemap")
    candidates = _build(
        [sankey, treemap],
        board_fingerprints={"fp-sankey"},
        board_slugs_older={"06-cost-treemap"},
    )
    assert [c.slug for c in candidates] == ["06-cost-treemap"]
    assert candidates[0].novelty == NOVELTY_OLDER
    assert candidates[0].alias == "f1"
    fresh = _build([treemap])
    assert fresh[0].novelty == 1.0


def test_unsolved_rows_never_become_candidates() -> None:
    assert _build([_row("02-annual-energy-flows", solved=False)]) == []


def test_open_specs_keys_mark_inputs_open() -> None:
    candidates = {c.slug: c for c in _build(ALL, specs_text=SPECS)}
    # horizons settled, scenarios null (open), resolution settled
    assert candidates["02-annual-energy-flows"].inputs_open == pytest.approx(0.5)
    assert candidates["04-energy-balance-week"].inputs_open == pytest.approx(1 / 3)
    assert candidates["03-emissions-by-source"].inputs_open == pytest.approx(2 / 3)
    assert candidates["11-technology-assumptions"].inputs_open == 1.0
    assert inputs_open("02-annual-energy-flows", None) == 0.0
    assert (
        inputs_open(
            "02-annual-energy-flows", {"planning_horizons": [2030], "scenarios": []}
        )
        == 0.0
    )
    assert set(PLOT_SPEC_KEYS) == {*SLUGS, *INPUT_SLUGS}


def test_without_specs_nothing_is_open_and_unparsable_specs_leave_all_open() -> None:
    assert all(c.inputs_open == 0.0 for c in _build(ALL, specs_text=None))
    # a specs file that settles nothing (or does not parse) is still a
    # negotiation in progress: every key is open
    assert all(c.inputs_open == 1.0 for c in _build(ALL, specs_text=": not yaml: ["))
    assert all(c.inputs_open == 1.0 for c in _build(ALL, specs_text="keys: {}"))


def test_stage_fit_follows_the_stage_and_a_brought_network_while_scoping() -> None:
    run = _row("02-annual-energy-flows")
    brought = _row("02-annual-energy-flows", "imported/elec.nc", run_id=None)
    by_stage = {
        stage: _build([run, brought], stage=stage)
        for stage in ("scoping", "pre-bundle", "post-oracle")
    }
    assert [c.stage_fit for c in by_stage["post-oracle"]] == [1.0, 1.0]
    assert [c.stage_fit for c in by_stage["pre-bundle"]] == [0.7, 0.7]
    assert [c.stage_fit for c in by_stage["scoping"]] == [0.5, STAGE_FIT_BROUGHT]


def test_event_mode_keeps_the_runs_networks() -> None:
    rows = [
        _row("02-annual-energy-flows", "runs/b/elec.nc", run_id="run-b"),
        _row("02-annual-energy-flows", "runs/a/elec.nc"),
        _row("06-cost-treemap", "runs/b/h2.nc", run_id="run-b"),
    ]
    candidates = _build(rows, mode="event", networks=["runs/b/elec.nc", "runs/b/h2.nc"])
    assert {c.scope_id for c in candidates} == {"runs/b/elec.nc", "runs/b/h2.nc"}
    seeded = _build(rows, mode="seed", networks=["runs/a/elec.nc"])
    assert [c.scope_id for c in seeded] == ["runs/a/elec.nc"]


def test_turn_mode_keeps_the_newest_three_solved_networks() -> None:
    rows = [
        _row("02-annual-energy-flows", f"runs/{i}/elec.nc", solved=i != 1)
        for i in range(5)
    ]
    candidates = _build(rows, mode="turn")
    assert [c.scope_id for c in candidates] == [
        "runs/0/elec.nc",
        "runs/2/elec.nc",
        "runs/3/elec.nc",
    ]
    assert len(candidates) == TURN_NETWORKS
    explicit = _build(rows, mode="turn", networks=["runs/4/elec.nc"])
    assert [c.scope_id for c in explicit] == ["runs/4/elec.nc"]


def test_the_cap_keeps_the_highest_priors() -> None:
    rows = [_row(slug, f"runs/{i}/elec.nc") for i in range(3) for slug in SLUGS]
    assert len(rows) > MAX_CANDIDATES
    candidates = _build(rows, topic="t", topic_plot_ids=("compare_system_cost",))
    assert len(candidates) == MAX_CANDIDATES
    assert [c.slug for c in candidates[:3]] == ["06-cost-treemap"] * 3
    assert [c.scope_id for c in candidates[:3]] == [
        f"runs/{i}/elec.nc" for i in range(3)
    ]
    assert min(c.prior for c in candidates) >= min(
        c.prior
        for c in _build(
            rows, cap=len(rows), topic="t", topic_plot_ids=("compare_system_cost",)
        )
    )
    assert [c.alias for c in candidates] == [
        f"f{i}" for i in range(1, MAX_CANDIDATES + 1)
    ]


def test_candidates_carry_the_rows_identity_and_cache_flag() -> None:
    row = _row("13-generator-dispatch", cached=True)
    (candidate,) = _build([row])
    assert candidate.row_id == row.row_id
    assert candidate.name == "Generator dispatch"
    assert candidate.role == row.role
    assert candidate.fingerprint == row.fingerprint
    assert candidate.cached is True
    assert replace(candidate, cached=False).cached is False


def _input(
    slug: str,
    scope: str = "planned-1",
    *,
    solved: bool = True,
    with_definition: bool = False,
) -> CandidateInput:
    plot = next(p for p in INPUT_PLOTS if p.slug == slug)
    definition = input_definition(plot, ["DE"], None) if with_definition else None
    return CandidateInput(
        row_id=f"inputs/planned/{scope}#{slug}",
        slug=slug,
        name=plot.name,
        scope_id=scope,
        scope_name="Planned run",
        run_id=None,
        solved=solved,
        role=plot.role,
        fingerprint=fingerprint(definition) if definition else f"fp:{scope}:{slug}",
        version=f"{plot.dataset}:1",
        family="inputs",
        scope_kind="planned",
        definition=definition,
    )


STEAM = TopicPin("technology_costs", {"family": "industry_steam"})
FIRING = TopicPin("technology_costs", {"family": "industry_firing"})


def _pinned_fingerprint(query: dict[str, str]) -> str:
    plot = input_plot("i16-technology-costs")
    assert plot is not None
    base = input_definition(plot, ["DE"], None)
    return fingerprint(parse_definition(base.source, base.form, query, []))


def test_a_topic_pin_is_a_candidate_per_pin_with_its_query_fixed() -> None:
    rows = [
        _input("i16-technology-costs", with_definition=True),
        _input("i06-transmission-grid"),
    ]
    pinned = _build(rows, stage="scoping", topic="t", topic_plot_ids=(STEAM, FIRING))
    costs = [c for c in pinned if c.slug == "i16-technology-costs"]
    assert [c.query for c in costs] == [
        {"family": "industry_steam"},
        {"family": "industry_firing"},
    ]
    assert all(c.prior == PRIOR_TOPIC for c in costs)
    assert {c.row_id for c in costs} == {
        "inputs/planned/planned-1#i16-technology-costs"
    }
    assert len({c.alias for c in costs}) == 2
    assert [c.fingerprint for c in costs] == [
        _pinned_fingerprint({"family": "industry_steam"}),
        _pinned_fingerprint({"family": "industry_firing"}),
    ]
    # the row as it stands is no candidate while the topic pins it
    assert all(c.query is not None for c in costs)
    assert topic_pins((STEAM, "capacity_mix", FIRING)) == {
        "i16-technology-costs": [STEAM.query, FIRING.query],
        "11-technology-assumptions": [STEAM.query, FIRING.query],
    }
    assert topic_slugs((STEAM, FIRING)) == [
        "11-technology-assumptions",
        "i16-technology-costs",
    ]


def test_a_pin_on_the_board_drops_that_pin_alone() -> None:
    rows = [_input("i16-technology-costs", with_definition=True)]
    left = _build(
        rows,
        stage="scoping",
        topic="t",
        topic_plot_ids=(STEAM, FIRING),
        board_fingerprints={_pinned_fingerprint({"family": "industry_steam"})},
    )
    assert [c.query for c in left] == [{"family": "industry_firing"}]


def test_a_pin_without_a_definition_or_that_does_not_parse_is_dropped() -> None:
    bad = TopicPin("technology_costs", {"family": "industry_steam", "n": 99})
    assert (
        _build(
            [_input("i16-technology-costs", with_definition=True)],
            stage="scoping",
            topic="t",
            topic_plot_ids=(bad,),
        )
        == []
    )
    assert (
        _build(
            [_input("i16-technology-costs")],
            stage="scoping",
            topic="t",
            topic_plot_ids=(STEAM,),
        )
        == []
    )


def test_input_plots_join_a_turn_and_fit_scoping_best() -> None:
    rows = [
        _row("02-annual-energy-flows"),
        _input("i06-transmission-grid"),
        _input("i01-built-up-areas"),
    ]
    candidates = {c.slug: c for c in _build(rows, stage="scoping")}
    grid = candidates["i06-transmission-grid"]
    assert grid.family == "inputs"
    assert grid.scope_kind == "planned"
    assert grid.stage_fit == STAGE_FIT_INPUTS["scoping"] == 1.0
    assert grid.prior == PRIOR_INPUT_FIRST
    assert candidates["i01-built-up-areas"].prior == PRIOR_REST
    assert candidates["02-annual-energy-flows"].stage_fit < grid.stage_fit
    late = {c.slug: c for c in _build(rows, stage="post-oracle")}
    assert late["i06-transmission-grid"].stage_fit == STAGE_FIT_INPUTS["post-oracle"]


def test_input_plots_stay_out_unless_wanted_and_drawable() -> None:
    rows = [
        _row("02-annual-energy-flows"),
        _input("i06-transmission-grid"),
        _input("i02-wind-capacity-factor-cells", solved=False),
    ]
    assert [c.slug for c in _build(rows, networks=[], with_inputs=True)] == [
        "i06-transmission-grid"
    ]
    assert [c.slug for c in _build(rows, with_inputs=False)] == [
        "02-annual-energy-flows"
    ]


def test_an_input_plots_inputs_are_the_countries() -> None:
    open_ = _build(
        [_input("i05-existing-power-plants")],
        specs_text="schema_version: 1\nkeys:\n  topic_card: {value: x}\n",
    )
    assert open_[0].inputs_open == 1.0
    settled = _build(
        [_input("i05-existing-power-plants")],
        specs_text="schema_version: 1\nkeys:\n  countries: {value: [ES, PT]}\n",
    )
    assert settled[0].inputs_open == 0.0


INDUSTRY_PLOT_IDS = (
    "capacity_mix",
    "compare_system_cost",
    "region_map",
    "industrial_sites",
    "emission_history",
    "energy_balance",
    "industry_heat_demand",
    "geothermal_temperature",
)


def _study_rows(networks: int) -> list[CandidateInput]:
    """Every results plot on `networks` solved networks (newest first) and
    every input plot of the study's run, as a post-oracle turn reads them."""
    results = [
        _row(slug, f"runs/{i}/elec.nc", run_id=f"run-{i}")
        for i in range(networks)
        for slug in SLUGS
    ]
    inputs = [_input(slug, "run-0") for slug in INPUT_SLUGS]
    return [*results, *inputs]


def test_a_turn_keeps_every_drawable_input_plot_under_the_cap() -> None:
    """Replays the shape of the 2026-10-30 11:05-11:13 decisions (two solved
    networks, the industry topic): the results plots' catalogue order no
    longer pushes the rest-prior input maps past the cap."""
    rows = _study_rows(2)
    assert len(rows) > MAX_CANDIDATES
    candidates = _build(
        rows, topic="industrial-decarbonisation", topic_plot_ids=INDUSTRY_PLOT_IDS
    )
    assert len(candidates) == MAX_CANDIDATES
    inputs = [c for c in candidates if c.family == "inputs"]
    assert sorted(c.slug for c in inputs) == sorted(INPUT_SLUGS)
    assert "i13-geothermal-temperature" in {c.slug for c in inputs}
    results = [c for c in candidates if c.family == "results"]
    assert len(results) == MAX_CANDIDATES - len(INPUT_SLUGS) >= TURN_RESULTS_FLOOR
    # the results places go to the highest-sorted results rows: the topic's
    assert {c.slug for c in results} == {
        "14-capacity-by-region",
        "02-annual-energy-flows",
        "06-cost-treemap",
        "10-price-by-region",
    }
    assert {c.prior for c in results} == {PRIOR_TOPIC}
    # the order (topic, first look, catalogue) and the aliases are unchanged
    uncapped = _build(
        rows,
        cap=len(rows),
        topic="industrial-decarbonisation",
        topic_plot_ids=INDUSTRY_PLOT_IDS,
    )
    kept = {c.row_id for c in candidates}
    assert [c.row_id for c in candidates] == [
        c.row_id for c in uncapped if c.row_id in kept
    ]
    assert [c.alias for c in candidates] == [
        f"f{i}" for i in range(1, MAX_CANDIDATES + 1)
    ]


def test_the_input_reserve_holds_at_most_the_cap_less_the_results_floor() -> None:
    rows = [
        *_study_rows(3),
        # a pinned plot is a row per pin: more input rows than the catalogue
        _input("i16-technology-costs", "run-0", with_definition=True),
    ]
    pins = (STEAM, FIRING)
    candidates = _build(rows, topic="t", topic_plot_ids=pins, cap=10)
    assert len(candidates) == 10
    assert sum(c.family == "inputs" for c in candidates) == 10 - TURN_RESULTS_FLOOR
    assert sum(c.family == "results" for c in candidates) == TURN_RESULTS_FLOOR
    # the inputs kept are the highest-sorted ones: the pins, then the first look
    assert [c.slug for c in candidates if c.family == "inputs"][:4] == [
        "i16-technology-costs",
        "i16-technology-costs",
        "i02-wind-capacity-factor-cells",
        "i06-transmission-grid",
    ]


def test_fewer_drawable_inputs_leave_their_places_to_the_results() -> None:
    rows = [
        *[_row(slug, f"runs/{i}/elec.nc") for i in range(2) for slug in SLUGS],
        _input("i06-transmission-grid"),
        _input("i13-geothermal-temperature"),
    ]
    candidates = _build(rows)
    assert len(candidates) == MAX_CANDIDATES
    assert sum(c.family == "inputs" for c in candidates) == 2
    assert sum(c.family == "results" for c in candidates) == MAX_CANDIDATES - 2


def test_seed_and_event_decisions_share_the_cap_by_order_alone() -> None:
    rows = _study_rows(2)
    networks = ["runs/0/elec.nc", "runs/1/elec.nc"]
    event = _build(rows, mode="event", networks=networks, with_inputs=True)
    assert len(event) == MAX_CANDIDATES
    # by prior and catalogue order the results rows come first; the
    # rest-prior input maps fall past the cap
    assert "i13-geothermal-temperature" not in {c.slug for c in event}
    assert (
        event
        == _build(rows, mode="event", networks=networks, cap=len(rows))[:MAX_CANDIDATES]
    )
    seed = _build(rows, mode="seed", networks=["runs/0/elec.nc"], with_inputs=False)
    assert len(seed) == len(SLUGS)
    assert all(c.family == "results" for c in seed)


def test_an_industry_topic_lifts_the_industrial_sites() -> None:
    rows = [_input("i06-transmission-grid"), _input("i11-industrial-sites")]
    plain = {c.slug: c for c in _build(rows, stage="scoping")}
    assert plain["i11-industrial-sites"].prior == PRIOR_REST
    industry = {
        c.slug: c
        for c in _build(
            rows,
            stage="scoping",
            topic="industrial-decarbonisation",
            topic_plot_ids=("industrial_sites", "capacity_mix"),
        )
    }
    assert industry["i11-industrial-sites"].prior == PRIOR_TOPIC


def test_a_heat_topic_lifts_the_heat_maps() -> None:
    rows = [
        _input("i06-transmission-grid"),
        _input("i12-district-heating-areas"),
        _input("i13-geothermal-temperature"),
        _input("i15-final-energy-use"),
    ]
    heat = {
        c.slug: c
        for c in _build(
            rows,
            stage="scoping",
            topic="municipal-heat",
            topic_plot_ids=(
                "district_heating_areas",
                "geothermal_temperature",
                "energy_balance",
            ),
        )
    }
    assert heat["i12-district-heating-areas"].prior == PRIOR_TOPIC
    assert heat["i13-geothermal-temperature"].prior == PRIOR_TOPIC
    assert heat["i15-final-energy-use"].prior == PRIOR_TOPIC
    assert heat["i06-transmission-grid"].prior < PRIOR_TOPIC
