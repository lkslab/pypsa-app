"""Layer 0: the deterministic prior over the figures a decision can show. Pure.

A `Candidate` is one ledger row (a catalogue plot on one network) with the
features the ranker reads: a prior from the study's topic card and the #412
first-look set, its novelty against the Results board, how well the stage
fits, whether its inputs are still being negotiated in the specs, and
whether its chart is already rendered. `build_candidates` filters, orders
and aliases the rows (`f1..fN`); with no decision provider the prior alone
seeds a board, and it is the fallback whenever layer 1 fails.

The ledger row type lives in `services/charts/ledger.py`; this module takes
the flat `CandidateInput` so it never depends on it, nor on a project or
the database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.services.charts.catalogue import PLOTS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.gate import Mode

# Rows a decision considers; with `questions.BATCH` 40 and four other
# questions, one request.
MAX_CANDIDATES: Final = 24
# Solved networks a plain turn looks at, newest first.
TURN_NETWORKS: Final = 3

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
# spatial cards (`network_map`, `flow_map`) have no catalogue plot yet;
# `capacity_mix` is read through the annual energy flows until a capacity
# plot exists.
TOPIC_PLOT_SLUGS: Final[Mapping[str, tuple[str, ...]]] = {
    "capacity_mix": ("02-annual-energy-flows",),
    "compare_system_cost": ("06-cost-treemap",),
    "dispatch_weeks": ("04-energy-balance-week", "12-storage-dispatch"),
    "price_duration": ("09-price-duration-curve",),
    "price_heatmap": ("09-price-duration-curve",),
    "marginal_prices": ("07-commodity-prices", "10-price-by-region"),
    "region_map": ("10-price-by-region",),
    "network_map": (),
    "flow_map": (),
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
}

_CATALOGUE_ORDER: Final[Mapping[str, int]] = {p.slug: p.number for p in PLOTS}


@dataclass(frozen=True)
class CandidateInput:
    """One available ledger row, flattened: what `build_candidates` reads."""

    row_id: str
    slug: str
    name: str
    network_path: str
    network_name: str
    run_id: str | None
    solved: bool
    role: str
    fingerprint: str | None
    record_version: str
    cached: bool = False
    """The chart cache holds the row's definition for this record version;
    the caller reads the cache key, this module only carries the flag."""


@dataclass(frozen=True)
class Candidate:
    """One ledger row with its layer-0 features and alias."""

    row_id: str
    slug: str
    name: str
    network_path: str
    network_name: str
    role: str
    fingerprint: str | None
    alias: str
    prior: float
    novelty: float
    stage_fit: float
    inputs_open: float
    cached: bool


def topic_slugs(topic_plot_ids: Iterable[str]) -> list[str]:
    """The catalogue slugs a topic card's plot ids resolve to, in card order,
    each once; unknown ids resolve to nothing."""
    slugs: list[str] = []
    for plot_id in topic_plot_ids:
        for slug in TOPIC_PLOT_SLUGS.get(plot_id, ()):
            if slug not in slugs:
                slugs.append(slug)
    return slugs


def prior(slug: str, topic_order: Mapping[str, int]) -> float:
    if slug in topic_order:
        return PRIOR_TOPIC
    if slug in FIRST_LOOK_SLUGS:
        return PRIOR_FIRST_LOOK
    return PRIOR_REST


def stage_fit(stage: Stage, *, brought: bool) -> float:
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
        if entry.solved and entry.network_path not in paths:
            paths.append(entry.network_path)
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
    topic_plot_ids: Sequence[str],
    stage: Stage,
    specs_text: str | None,
    networks: Sequence[str] | None,
    cap: int = MAX_CANDIDATES,
) -> list[Candidate]:
    """The candidates of one decision, highest prior first, aliased `f1..`.

    Unsolved rows and rows whose fingerprint is on the board are dropped;
    `board_slugs_older` halves the novelty of a plot the board holds for an
    older record version. `networks` keeps only those paths (seed: the
    record; event: the run's networks); in turn mode None means the first
    `TURN_NETWORKS` solved networks of `inputs`, newest first. The topic
    card's plots (`topic_plot_ids`, ignored without a `topic`) lead in card
    order, then the first-look set, then the rest in catalogue order; the
    networks keep their input order within a plot. `cap` keeps the highest.
    """
    if networks is None and mode == "turn":
        networks = _turn_networks(inputs)
    kept = set(networks) if networks is not None else None
    topic_order = (
        {slug: i for i, slug in enumerate(topic_slugs(topic_plot_ids))} if topic else {}
    )
    settled = settled_entries(specs_text) if specs_text else None
    network_order = {e.network_path: i for i, e in reversed(list(enumerate(inputs)))}
    rows: list[CandidateInput] = [
        entry
        for entry in inputs
        if entry.solved
        and (kept is None or entry.network_path in kept)
        and not (entry.fingerprint and entry.fingerprint in board_fingerprints)
    ]
    rows.sort(
        key=lambda e: (
            -prior(e.slug, topic_order),
            topic_order.get(e.slug, len(topic_order)),
            _CATALOGUE_ORDER.get(e.slug, len(_CATALOGUE_ORDER) + 1),
            network_order[e.network_path],
        )
    )
    return [
        Candidate(
            row_id=entry.row_id,
            slug=entry.slug,
            name=entry.name,
            network_path=entry.network_path,
            network_name=entry.network_name,
            role=entry.role,
            fingerprint=entry.fingerprint,
            alias=f"f{i}",
            prior=prior(entry.slug, topic_order),
            novelty=NOVELTY_OLDER if entry.slug in board_slugs_older else 1.0,
            stage_fit=stage_fit(stage, brought=entry.run_id is None),
            inputs_open=inputs_open(entry.slug, settled),
            cached=entry.cached,
        )
        for i, entry in enumerate(rows[:cap], start=1)
    ]


__all__ = [
    "FIRST_LOOK_SLUGS",
    "MAX_CANDIDATES",
    "NOVELTY_OLDER",
    "PLOT_SPEC_KEYS",
    "PRIOR_FIRST_LOOK",
    "PRIOR_REST",
    "PRIOR_TOPIC",
    "STAGE_FIT",
    "STAGE_FIT_BROUGHT",
    "TOPIC_PLOT_SLUGS",
    "TURN_NETWORKS",
    "Candidate",
    "CandidateInput",
    "build_candidates",
    "inputs_open",
    "prior",
    "stage_fit",
    "topic_slugs",
]
