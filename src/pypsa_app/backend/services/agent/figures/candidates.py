"""Layer 0: the deterministic prior over the figures a decision can show. Pure.

A `Candidate` is one ledger row (a results plot on one network, or an input
plot on a study's planned run or run) with the features the ranker reads: a
prior from the study's topic card and the first-look sets, its novelty
against the board, how well the stage
fits, whether its inputs are still being negotiated in the specs, and
whether its chart is already rendered. `build_candidates` filters, orders
and aliases the rows (`f1..fN`); with no decision provider the prior alone
seeds a board, and it is the fallback whenever layer 1 fails.

The ledger row type lives in `services/charts/ledger.py`; this module takes
the flat `CandidateInput` so it never depends on it, nor on a project or
the database.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.services.charts.board import fingerprint
from pypsa_app.backend.services.charts.catalogue import PLOTS
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.catalogue import INPUT_PLOTS
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from pypsa_app.backend.schemas.boards import PlotFamily, ScopeKind
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.gate import Mode

# Rows a decision considers; with `questions.BATCH` 40 and four other
# questions, one request.
MAX_CANDIDATES: Final = 24
# Solved networks a plain turn looks at, newest first.
TURN_NETWORKS: Final = 3
# Results rows a plain turn keeps at least: the rest of the cap is reserved
# for the input plots, so a post-oracle turn with two or three networks still
# carries every drawable one (the catalogue's 17 and a pinned variant fit in
# the 18 left). Without the reserve the results plots' catalogue order put
# the rest-prior input maps past the cap (the Germany industry-heat study of
# 2026-10-30: the rock temperature was no candidate when geothermal came up).
TURN_RESULTS_FLOOR: Final = 6

# Priors by where a plot comes from.
PRIOR_TOPIC: Final = 0.75
PRIOR_FIRST_LOOK: Final = 0.60
PRIOR_REST: Final = 0.45
# Novelty of a plot whose slug is on the board for an older record version.
NOVELTY_OLDER: Final = 0.5
# How well a stage fits a results figure, and a user-brought network while
# scoping (there is nothing else to talk about).
STAGE_FIT: Final[Mapping[str, float]] = {
    "post-oracle": 1.0,
    "pre-bundle": 0.7,
    "scoping": 0.5,
}
STAGE_FIT_BROUGHT: Final = 0.8
# An input plot fits the other way round: it helps most while the study is
# chosen and least once its results are in (lkslab/pypsa-app#496).
STAGE_FIT_INPUTS: Final[Mapping[str, float]] = {
    "scoping": 1.0,
    "pre-bundle": 0.8,
    "post-oracle": 0.4,
}
# The input plots a modeller looks at first: the grid and the wind resource.
PRIOR_INPUT_FIRST: Final = 0.60
INPUT_FIRST_LOOK: Final[frozenset[str]] = frozenset(
    {"i06-transmission-grid", "i02-wind-capacity-factor-cells"}
)

# #412's first-look set: the sankey, the horizon balance, the cost treemap
# and the generator dispatch.
FIRST_LOOK_SLUGS: Final[frozenset[str]] = frozenset(
    {
        "02-annual-energy-flows",
        "05-energy-balance-horizon",
        "06-cost-treemap",
        "13-generator-dispatch",
    }
)

# A topic card's `plots[].id` to the catalogue slugs that stand for it. The
# `flow_map` card has no catalogue plot yet.
TOPIC_PLOT_SLUGS: Final[Mapping[str, tuple[str, ...]]] = {
    # Before a network exists the existing fleet stands in for its mix.
    "capacity_mix": (
        "14-capacity-by-region",
        "02-annual-energy-flows",
        "i07-capacity-by-fuel",
    ),
    "compare_system_cost": ("06-cost-treemap",),
    "dispatch_weeks": ("04-energy-balance-week", "12-storage-dispatch"),
    "price_duration": ("09-price-duration-curve",),
    "price_heatmap": ("09-price-duration-curve",),
    "marginal_prices": ("07-commodity-prices", "10-price-by-region"),
    "region_map": ("14-capacity-by-region", "10-price-by-region"),
    # Before a network exists the grid it starts from stands in for its map.
    "network_map": ("14-capacity-by-region", "i06-transmission-grid"),
    "flow_map": (),
    "industrial_sites": ("i11-industrial-sites",),
    "district_heating_areas": ("i12-district-heating-areas",),
    "geothermal_temperature": ("i13-geothermal-temperature",),
    "emission_history": ("i14-emission-history",),
    "energy_balance": ("i15-final-energy-use",),
    "industry_heat_demand": ("i17-industry-heat-by-temperature-band",),
    # A run's own costs once its network exists, technology-data's before.
    "technology_costs": ("11-technology-assumptions", "i16-technology-costs"),
}

# The specs keys a plot's drawing depends on: while they are open the figure
# may be of the wrong horizon, resolution or case.
_HORIZON_KEYS: Final = ("planning_horizons", "scenarios")
_TIME_AXIS_KEYS: Final = (*_HORIZON_KEYS, "temporal_resolution")
PLOT_SPEC_KEYS: Final[Mapping[str, tuple[str, ...]]] = {
    "01-energy-flow-graph": _HORIZON_KEYS,
    "02-annual-energy-flows": _HORIZON_KEYS,
    "03-emissions-by-source": (*_HORIZON_KEYS, "emissions_target"),
    "04-energy-balance-week": _TIME_AXIS_KEYS,
    "05-energy-balance-horizon": _TIME_AXIS_KEYS,
    "06-cost-treemap": _HORIZON_KEYS,
    "07-commodity-prices": _HORIZON_KEYS,
    "08-fuel-prices": _HORIZON_KEYS,
    "09-price-duration-curve": _TIME_AXIS_KEYS,
    "10-price-by-region": (*_HORIZON_KEYS, "spatial_resolution"),
    "11-technology-assumptions": ("assumptions",),
    "12-storage-dispatch": _TIME_AXIS_KEYS,
    "13-generator-dispatch": _TIME_AXIS_KEYS,
    "14-capacity-by-region": (*_HORIZON_KEYS, "spatial_resolution"),
    # every input map frames the study's countries
    **{plot.slug: ("countries",) for plot in INPUT_PLOTS},
    # the cost table is the first horizon's; countries play no part
    "i16-technology-costs": ("planning_horizons",),
}

# Results plots in catalogue order, then the input plots in theirs.
_CATALOGUE_ORDER: Final[Mapping[str, int]] = {
    **{p.slug: p.number for p in PLOTS},
    **{p.slug: 100 + p.number for p in INPUT_PLOTS},
}


@dataclass(frozen=True)
class CandidateInput:
    """One available ledger row, flattened: what `build_candidates` reads.
    `scope_id` is the network path of a results plot, the run or session id
    of an input plot; `solved` means drawable (a solved record, a stored
    dataset)."""

    row_id: str
    slug: str
    name: str
    scope_id: str
    scope_name: str
    run_id: str | None
    solved: bool
    role: str
    fingerprint: str | None
    version: str
    family: PlotFamily = "results"
    scope_kind: ScopeKind = "network"
    cached: bool = False
    """The chart cache holds the row's definition for this record version;
    the caller reads the cache key, this module only carries the flag."""
    definition: ChartDefinition | None = None
    """The row's definition, what a topic's pin is merged over."""


@dataclass(frozen=True)
class TopicPin:
    """A topic card's plot entry that fixes part of the plot's query: the
    same plot id may be listed several times with different pins, and each
    pin is a candidate of its own."""

    plot_id: str
    query: Mapping[str, Any]


@dataclass(frozen=True)
class Candidate:
    """One ledger row with its layer-0 features and alias."""

    row_id: str
    slug: str
    name: str
    scope_id: str
    scope_name: str
    role: str
    fingerprint: str | None
    alias: str
    prior: float
    novelty: float
    stage_fit: float
    inputs_open: float
    cached: bool
    family: PlotFamily = "results"
    scope_kind: ScopeKind = "network"
    query: Mapping[str, Any] | None = None
    """The query fields a topic's pin fixes, merged over the row's definition
    when the candidate fires; None for the row as it stands."""


logger = logging.getLogger(__name__)


def _plot_id(entry: str | TopicPin) -> str:
    return entry if isinstance(entry, str) else entry.plot_id


def topic_slugs(topic_plot_ids: Iterable[str | TopicPin]) -> list[str]:
    """The catalogue slugs a topic card's plot ids resolve to, in card order,
    each once; unknown ids resolve to nothing."""
    slugs: list[str] = []
    for entry in topic_plot_ids:
        for slug in TOPIC_PLOT_SLUGS.get(_plot_id(entry), ()):
            if slug not in slugs:
                slugs.append(slug)
    return slugs


def topic_pins(
    topic_plot_ids: Iterable[str | TopicPin],
) -> dict[str, list[Mapping[str, Any]]]:
    """Per catalogue slug the queries the topic pins on it, in card order; a
    slug the card lists only unpinned is absent."""
    pins: dict[str, list[Mapping[str, Any]]] = {}
    for entry in topic_plot_ids:
        if not isinstance(entry, TopicPin):
            continue
        for slug in TOPIC_PLOT_SLUGS.get(entry.plot_id, ()):
            pins.setdefault(slug, []).append(entry.query)
    return pins


def pinned_fingerprint(entry: CandidateInput, query: Mapping[str, Any]) -> str | None:
    """The fingerprint of `entry`'s definition with `query` merged over it,
    None when the row has no definition or the pin does not parse."""
    if entry.definition is None:
        return None
    definition = entry.definition
    try:
        pinned = parse_definition(
            definition.source,
            definition.form,
            {**definition.query, **query},
            definition.networks,
            definition.facet,
        )
    except (ChartRenderError, ValueError):
        logger.warning(
            "figure ranker: the topic's pin %r on %s does not parse",
            dict(query),
            entry.slug,
            exc_info=True,
        )
        return None
    return fingerprint(pinned)


def prior(slug: str, topic_order: Mapping[str, int]) -> float:
    if slug in topic_order:
        return PRIOR_TOPIC
    if slug in FIRST_LOOK_SLUGS:
        return PRIOR_FIRST_LOOK
    if slug in INPUT_FIRST_LOOK:
        return PRIOR_INPUT_FIRST
    return PRIOR_REST


def stage_fit(stage: Stage, *, brought: bool, family: PlotFamily = "results") -> float:
    if family == "inputs":
        return STAGE_FIT_INPUTS[stage]
    if stage == "scoping" and brought:
        return STAGE_FIT_BROUGHT
    return STAGE_FIT[stage]


def inputs_open(slug: str, settled: Mapping[str, object] | None) -> float:
    """The share of the plot's spec keys still unsettled: 0 without specs
    (nothing is being negotiated) or when every key is settled."""
    if settled is None:
        return 0.0
    keys = PLOT_SPEC_KEYS.get(slug, _HORIZON_KEYS)
    open_keys = [k for k in keys if settled.get(k) is None]
    return len(open_keys) / len(keys)


def _turn_networks(inputs: Sequence[CandidateInput]) -> list[str]:
    """The first `TURN_NETWORKS` distinct solved networks in input order (the
    caller lists records newest first)."""
    paths: list[str] = []
    for entry in inputs:
        if entry.family != "results":
            continue
        if entry.solved and entry.scope_id not in paths:
            paths.append(entry.scope_id)
        if len(paths) == TURN_NETWORKS:
            break
    return paths


def build_candidates(  # noqa: PLR0913
    inputs: Sequence[CandidateInput],
    *,
    mode: Mode,
    board_fingerprints: set[str],
    board_slugs_older: set[str],
    topic: str | None,
    topic_plot_ids: Sequence[str | TopicPin],
    stage: Stage,
    specs_text: str | None,
    networks: Sequence[str] | None,
    with_inputs: bool = True,
    cap: int = MAX_CANDIDATES,
) -> list[Candidate]:
    """The candidates of one decision, highest prior first, aliased `f1..`.

    Unsolved rows and rows whose fingerprint is on the board are dropped;
    `board_slugs_older` halves the novelty of a plot the board holds for an
    older record version. `networks` keeps only those paths (seed: the
    record; event: the run's networks); in turn mode None means the first
    `TURN_NETWORKS` solved networks of `inputs`, newest first. `networks`
    narrows the results plots only; `with_inputs` keeps the input plots
    (drawable ones only). The topic card's plots (`topic_plot_ids`, ignored
    without a `topic`) lead in card order, then the first-look sets, then the
    rest in catalogue order (results before inputs); the scopes keep their
    input order within a plot. A plot the topic pins (`TopicPin` entries) is
    one candidate per pin, its query fixed and its fingerprint the pinned
    definition's, and not a candidate as the row stands. `cap` keeps the
    highest; in turn mode the input rows hold `cap - TURN_RESULTS_FLOOR`
    places of it first (in the same order), the results rows the rest, and
    only when fewer inputs are drawable do the results take their places.
    Seed and event decisions share the cap by order alone.
    """
    if networks is None and mode == "turn":
        networks = _turn_networks(inputs)
    kept = set(networks) if networks is not None else None
    topic_order = (
        {slug: i for i, slug in enumerate(topic_slugs(topic_plot_ids))} if topic else {}
    )
    pins = topic_pins(topic_plot_ids) if topic else {}
    settled = settled_entries(specs_text) if specs_text else None
    scope_order = {e.scope_id: i for i, e in reversed(list(enumerate(inputs)))}

    def wanted(entry: CandidateInput) -> bool:
        if entry.family == "inputs":
            return with_inputs
        return kept is None or entry.scope_id in kept

    def variants(
        entry: CandidateInput,
    ) -> list[tuple[CandidateInput, Mapping[str, Any] | None, str | None]]:
        if entry.slug not in pins:
            return [(entry, None, entry.fingerprint)]
        pinned = [(entry, q, pinned_fingerprint(entry, q)) for q in pins[entry.slug]]
        return [(e, q, fp) for e, q, fp in pinned if fp is not None]

    rows = [
        (entry, query, fp)
        for entry in inputs
        if entry.solved and wanted(entry)
        for entry, query, fp in variants(entry)
        if not (fp and fp in board_fingerprints)
    ]
    rows.sort(
        key=lambda r: (
            -prior(r[0].slug, topic_order),
            topic_order.get(r[0].slug, len(topic_order)),
            _CATALOGUE_ORDER.get(r[0].slug, 1000),
            scope_order[r[0].scope_id],
        )
    )
    rows = _capped(rows, cap, reserve_inputs=mode == "turn")
    return [
        Candidate(
            row_id=entry.row_id,
            slug=entry.slug,
            name=entry.name,
            scope_id=entry.scope_id,
            scope_name=entry.scope_name,
            role=entry.role,
            fingerprint=fp,
            alias=f"f{i}",
            prior=prior(entry.slug, topic_order),
            novelty=NOVELTY_OLDER if entry.slug in board_slugs_older else 1.0,
            stage_fit=stage_fit(
                stage, brought=entry.run_id is None, family=entry.family
            ),
            inputs_open=inputs_open(entry.slug, settled),
            cached=entry.cached,
            family=entry.family,
            scope_kind=entry.scope_kind,
            query=query,
        )
        for i, (entry, query, fp) in enumerate(rows, start=1)
    ]


def _capped[T: tuple[CandidateInput, Any, Any]](
    rows: list[T], cap: int, *, reserve_inputs: bool
) -> list[T]:
    """The first `cap` of the sorted `rows`; with `reserve_inputs` the input
    rows take up to `cap - TURN_RESULTS_FLOOR` places before the results rows
    are counted, the order of `rows` kept."""
    if len(rows) <= cap:
        return rows
    if not reserve_inputs:
        return rows[:cap]
    reserve = max(cap - TURN_RESULTS_FLOOR, 0)
    inputs = [i for i, row in enumerate(rows) if row[0].family == "inputs"]
    kept = set(inputs[:reserve])
    for i in range(len(rows)):
        if len(kept) >= cap:
            break
        kept.add(i)
    return [row for i, row in enumerate(rows) if i in kept]


__all__ = [
    "FIRST_LOOK_SLUGS",
    "INPUT_FIRST_LOOK",
    "MAX_CANDIDATES",
    "NOVELTY_OLDER",
    "PLOT_SPEC_KEYS",
    "PRIOR_FIRST_LOOK",
    "PRIOR_INPUT_FIRST",
    "PRIOR_REST",
    "PRIOR_TOPIC",
    "STAGE_FIT",
    "STAGE_FIT_BROUGHT",
    "STAGE_FIT_INPUTS",
    "TOPIC_PLOT_SLUGS",
    "TURN_NETWORKS",
    "TURN_RESULTS_FLOOR",
    "Candidate",
    "CandidateInput",
    "build_candidates",
    "inputs_open",
    "prior",
    "stage_fit",
    "topic_slugs",
]
