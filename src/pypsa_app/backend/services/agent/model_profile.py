"""Model execution profiles: what a bundle's run needs to invoke a model the
way its Snakefile does, and the config layering the fold reproduces.

A profile is app-owned: the target templates the run builds, the verify
templates the post-run checks read, and the one deployment config every
study starts from (the solver, a fact of this installation rather than of
any study, so no card or specs key could honestly justify it). Templates
render against the effective config (`config.default.yaml` <- the workdir's
own `config.yaml` when present <- the submission's config text), so a study that
moves `run.name` or `planning_horizons` retargets correctly.

Ported from zygon's `referee/workspace.py` (`deep_merge`, `effective_config`,
`render_templates`, `_render_one`, `render_targets`) as pure functions over
an explicit workdir. Zygon's snakemake-binary resolution and per-model env
knobs are not ported: this app always invokes the standard toolchain.

The profile also carries the harness's one execution judgment,
`sharing_decision`: whether a submission's scenarios can share pypsa-eur's
pre-composition resources (`run.shared_resources.policy: base`) or each has
to build its own, read off which config keys the scenarios vary.
"""

import copy
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.bundle import Invocation
from pypsa_app.backend.workflows.profile import VerifyStage

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_MISSING = object()


class ProfileError(DomainError):
    """A model profile could not be loaded or rendered."""

    status_code = 422


class ModelProfile(BaseModel):
    """One model's execution profile."""

    model: str
    targets: list[str]
    verify: dict[VerifyStage, str]
    # Layer zero of every fold: deployment facts, never study decisions.
    base_config: dict[str, Any]
    # Snakemake flags every local run of this model needs besides its targets.
    flags: list[str] = []
    # The same for a run on a cluster backend, whose own Snakemake profile
    # sets the job and core counts.
    cluster_flags: list[str] = []
    # `run.shared_resources.exclude` under policy "base": resource file name
    # prefixes kept per scenario although they carry no run wildcard.
    shared_resources_exclude: list[str] = []
    # Dotted config keys a horizon-free, hence shared, job reads. A scenario
    # that changes one of them cannot share the pre-composition stack: the
    # shared job is built from the base config and the override is silently
    # dead. Empty means the model has no shareable stage.
    base_shared_key_prefixes: tuple[str, ...] = ()
    # Keys under a shared prefix that only the per-scenario composition
    # reads: a scenario changing one of them (or a key below it) shares the
    # stack regardless.
    compose_only_keys: tuple[str, ...] = ()


# pypsa-eur a6c45e5a, re-checked at the fork's d31ad9fa (endogenous industry
# heat: build_industry_sector_ratios_endogenous, horizon-free, reads
# sector.industry_t.endogenise_sectors, covered by the "sector" prefix), at the
# steel/cement, temporal-load, shipping and waste ports, f55cdf34
# (build_industry_plants, horizon-free, reads countries;
# retrieve_ffe_industry_load_profiles reads nothing;
# build_industrial_energy_demand_per_node reads sector.endogenous_sectors and the
# snapshots but carries the horizon, so it is per scenario anyway) and at the
# e-biofuel port, d2e0d486 (no new rule; the routes are composed from sector.*):
# every config key some rule with a horizon-free output reads through
# config_provider. Derived from rules/build_electricity.smk,
# rules/build_sector.smk, rules/retrieve.smk and rules/common.smk; the rule
# named is the first reader, not the only one.
_EUR_BASE_SHARED_KEYS: tuple[str, ...] = (
    "countries",  # base_network, build_shapes, everything downstream
    "snapshots",  # base_network, build_cutout, build_electricity_demand
    "enable",  # the retrieve_* switches
    "load",  # build_electricity_demand
    "lines",  # base_network, simplify_network
    "links",  # base_network
    "transformers",  # base_network
    "clustering",  # simplify_network, cluster_network
    "atlite",  # build_cutout
    "renewable",  # build_renewable_profiles, determine_availability_matrix
    "conventional",  # build_powerplants
    "transmission_projects",  # add_transmission_projects_and_dlr
    "osm_network_release",  # retrieve_osm_prebuilt
    "energy",  # build_energy_totals
    "industry",  # build_industrial_production_per_country
    "solar_thermal",  # build_solar_thermal_profiles
    "plotting",  # base_network (colours), build_* summaries
    "data",  # dataset versions, resolved once at workflow construction
    "electricity.powerplants_filter",  # build_powerplants
    "electricity.custom_powerplants",  # build_powerplants
    "electricity.everywhere_powerplants",  # build_powerplants
    "electricity.base_network",  # base_network
    "electricity.renewable_carriers",  # build_renewable_profiles
    "electricity.conventional_carriers",  # cluster_network (aggregation)
    "electricity.extendable_carriers.Generator",  # cluster_network
    "electricity.voltages",  # base_network
    "electricity.max_hours",  # cluster_network
    "costs.emission_prices.rolling_window",  # build_monthly_prices
    "co2_budget.emissions_scope",  # build_co2_totals
    "solving.solver.name",  # time_aggregation
    "sector",  # build_hourly_heat_demand, build_transport_demand, ...
)

# Keys under `sector` that no rule with a horizon-free output reads: only
# compose_network / prepare_sector_network (per scenario) and solve_network
# consume them, so a scenario may vary them and still share the stack.
# Checked at the fork's 90c28a11 against rules/*.smk: `sector.industry_t` is
# read by build_industry_sector_ratios_endogenous for `endogenise_sectors`
# alone, and `sector.enhanced_geothermal` is a whole-block param of
# build_egs_potentials, whose script reads only `lcoe_bins` and the well and
# plant parameters (temperatures, parasitic_fraction, availability,
# producers_per_injector, flow_derating, lateral_length, lifetime,
# usd2021_to_eur); `enable` only gates compose_network's inputs
# (rules/compose.smk). The rules taking `sector` whole (build_hourly_heat_demand,
# build_transport_demand, build_district_heat_share,
# build_existing_heating_distribution) read neither block. A key not listed
# here, or the block above it, stays unshareable.
_EUR_COMPOSE_ONLY_KEYS: tuple[str, ...] = (
    "sector.enhanced_geothermal.enable",  # compose.smk input gate, solve_network
    "sector.enhanced_geothermal.industry_heat",  # prepare_sector_network
    "sector.enhanced_geothermal.flexible",  # prepare_sector_network, solve_network
    "sector.enhanced_geothermal.max_hours",  # prepare_sector_network
    "sector.enhanced_geothermal.max_boost",  # prepare_sector_network
    "sector.industry_t.heat100-200",  # prepare_sector_network
    "sector.industry_t.heat200-500",  # prepare_sector_network
    "sector.industry_t.heat500+",  # prepare_sector_network
    "sector.industry_t.must_run",  # prepare_sector_network
)


@dataclass(frozen=True)
class SharingDecision:
    """The harness's `run.shared_resources` for one submission, with the
    sentence that explains it to the user."""

    policy: Literal["base", False]
    exclude: list[str]
    reason: str
    # The scenario keys that forced per-scenario resources, sorted; empty
    # when the stack is shared.
    unshared_keys: list[str]


def _matches_prefix(key: str, prefix: str) -> bool:
    """Dotted-boundary match both ways: a change to `electricity` covers
    `electricity.max_hours`, and a change to `electricity.max_hours` matches
    the `electricity.max_hours` prefix."""
    return key == prefix or key.startswith(prefix + ".") or prefix.startswith(key + ".")


def _compose_only_exception(key: str, exceptions: Iterable[str]) -> str | None:
    """The compose-only key at or above `key`, or None. One way only: a
    change to the block above an exception covers keys a shared job reads."""
    for exception in exceptions:
        if key == exception or key.startswith(exception + "."):
            return exception
    return None


def sharing_decision(
    profile: ModelProfile, scenario_keys: Iterable[str]
) -> SharingDecision:
    """Share the pre-composition stack across the submission's scenarios
    unless one of them changes a key a shared job reads.

    Only scenario overrides matter: the common changes vary nothing between
    scenarios. `false` rebuilds the whole pre-composition chain per scenario,
    correctness over speed.
    """
    if not profile.base_shared_key_prefixes:
        return SharingDecision(
            policy=False,
            exclude=[],
            reason=f"{profile.model} has no shareable pre-composition stage",
            unshared_keys=[],
        )
    unshared: set[str] = set()
    spared: dict[str, str] = {}
    for key in scenario_keys:
        if not any(_matches_prefix(key, p) for p in profile.base_shared_key_prefixes):
            continue
        exception = _compose_only_exception(key, profile.compose_only_keys)
        if exception is None:
            unshared.add(key)
        else:
            spared[key] = exception
    if unshared:
        return SharingDecision(
            policy=False,
            exclude=[],
            reason=(
                "each scenario builds its own resources: "
                + ", ".join(sorted(unshared))
                + " is read before the scenarios split, so a shared build "
                "would ignore the change"
            ),
            unshared_keys=sorted(unshared),
        )
    compose_only = ""
    if spared:
        exceptions = sorted(set(spared.values()))
        compose_only = (
            " (" + ", ".join(exceptions) + " is read only when the scenario's "
            "network is composed, after the shared stack)"
        )
    return SharingDecision(
        policy="base",
        exclude=list(profile.shared_resources_exclude),
        reason=(
            f"the scenarios differ only after clustering{compose_only}, so the "
            "base, simplified and clustered networks and the profiles are built "
            "once and shared"
        ),
        unshared_keys=[],
    )


def scenario_config(cfg: Mapping[str, Any], name: str) -> dict[str, Any]:
    """`cfg` with `run.name` narrowed to one scenario, to render that
    scenario's own targets and verify paths."""
    narrowed = copy.deepcopy(dict(cfg))
    deep_set(narrowed, "run.name", name)
    return narrowed


_EUR_COMPOSED = "resources/{run.name}/networks/composed_{planning_horizons}.nc"
_EUR_SOLVED = "results/{run.name}/networks/solved_{planning_horizons}.nc"

PROFILES: dict[str, ModelProfile] = {
    "pypsa-eur": ModelProfile(
        model="pypsa-eur",
        # The network heads only, never `all`: the default target drags the
        # summary and plot tail into execution, and a cosmetic plot rule
        # failing would fail an otherwise good solve.
        targets=[_EUR_COMPOSED, _EUR_SOLVED],
        verify={"prepared": _EUR_COMPOSED, "solved": _EUR_SOLVED},
        # The default solver is gurobi, which needs a license this
        # deployment does not assume.
        base_config={
            "solving": {"solver": {"name": "highs", "options": "highs-default"}},
            # the eligibility raster the land-availability map reads at
            # region scale (`availability_grid_{tech}.nc`), cheap per country
            "atlite": {"save_availability_grid": True},
        },
        # Local execution refuses to start without a core count. One core
        # runs the jobs in sequence: pypsa-eur's build jobs are memory-heavy
        # and running them side by side exhausts a laptop, and with every
        # scenario in one DAG that sequence is the RAM-capped schedule.
        # --keep-going lets the other scenarios finish when one fails, so
        # each earns its own verdict. The checkout's default workflow
        # profile only selects a logger the app replaces with its own, so
        # it is switched off.
        flags=["--workflow-profile", "none", "--cores", "1", "--keep-going"],
        cluster_flags=["--workflow-profile", "none", "--keep-going"],
        # process_cost_data writes costs_{horizon}_processed.csv per run
        # (the wildcard keeps it per scenario) but compose_network asks for
        # it with the horizon already substituted, a wildcard-free path the
        # sharing rule would place under the shared root where nothing
        # produces it. Excluding the prefix keeps producer and consumer on
        # the per-scenario path.
        shared_resources_exclude=["costs_"],
        base_shared_key_prefixes=_EUR_BASE_SHARED_KEYS,
        compose_only_keys=_EUR_COMPOSE_ONLY_KEYS,
    ),
}


def load_profile(model: str) -> ModelProfile:
    """The model's execution profile."""
    profile = PROFILES.get(model)
    if profile is None:
        msg = f"no execution profile for {model}"
        raise ProfileError(msg)
    return profile


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Recursive dict merge, overlay wins. Lists and scalars replace outright."""
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _first_text(workdir: Path, candidates: tuple[str, ...]) -> str | None:
    """The text of the first candidate path that exists on disk."""
    for rel in candidates:
        path = workdir / rel
        if path.is_file():
            return path.read_text()
    return None


def effective_config(workdir: Path, overlay_text: str) -> dict[str, Any]:
    """The config a workflow run in `workdir` will actually see, layered the
    way snakemake layers it: `config.default.yaml` (fallback root-level),
    then the installed `config.yaml` (fallback root-level) when present,
    then the submission's config text. Payload fragments reach the effective
    config inside that text, folded in by the bundle service.
    """
    cfg: dict[str, Any] = {}
    default = _first_text(
        workdir, ("config/config.default.yaml", "config.default.yaml")
    )
    if default is not None:
        cfg = yaml.safe_load(default) or {}
    installed = _first_text(workdir, ("config/config.yaml", "config.yaml"))
    if installed is not None:
        cfg = deep_merge(cfg, yaml.safe_load(installed) or {})
    return deep_merge(cfg, yaml.safe_load(overlay_text) or {})


def prefixed(path: str, prefix: str) -> str:
    """`path` with the submission's run prefix injected after a leading
    `results/` or `resources/` segment (`results/a/b` becomes
    `results/<prefix>/a/b`), mirroring the fork's `get_rdir`. Unchanged for an
    empty prefix or any other root."""
    if not prefix:
        return path
    root, sep, rest = path.partition("/")
    if root in ("results", "resources") and sep:
        return f"{root}/{prefix}/{rest}"
    return path


def _deep_get(cfg: Mapping[str, Any], dotted: str) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def render_templates(templates: Sequence[str], cfg: Mapping[str, Any]) -> list[str]:
    """Expand `{dotted.key}` placeholders against `cfg`.

    A single-element list collapses to its element, a multi-element list fans
    out one rendered path per element, cross-producting when several
    placeholders in one template are lists. Order is template order, then
    list order per placeholder. A missing key raises `ProfileError` naming it.
    """
    out: list[str] = []
    for template in templates:
        out.extend(_render_one(template, cfg))
    return out


def _render_one(template: str, cfg: Mapping[str, Any]) -> list[str]:
    match = _PLACEHOLDER.search(template)
    if not match:
        return [template]
    key = match.group(1)
    value = _deep_get(cfg, key)
    if value is _MISSING:
        msg = f"target template key '{key}' absent from the effective config"
        raise ProfileError(msg)
    values = value if isinstance(value, list) else [value]
    if not values:
        msg = f"target template key '{key}' is an empty list"
        raise ProfileError(msg)
    rendered: list[str] = []
    for v in values:
        piece = template[: match.start()] + str(v) + template[match.end() :]
        rendered.extend(_render_one(piece, cfg))
    return rendered


def deep_set(mapping: dict[str, Any], dotted_key: str, value: Any) -> None:
    """Set a dotted path into `mapping`, creating nested dicts as needed.

    A non-dict intermediate is replaced outright, so a folded config change
    always wins over whatever shape was there before.
    """
    parts = dotted_key.split(".")
    node = mapping
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


_VERIFY_STAGE_ORDER: tuple[VerifyStage, ...] = ("prepared", "solved")


def run_targets(profile: ModelProfile, invocation: Invocation | None) -> list[str]:
    """Target templates, the invocation's when it overrides them, else the
    profile's own extended by `extra_targets`. Extending is the default,
    used as long as the profile's heads stay buildable.
    """
    if invocation is not None and invocation.targets is not None:
        return list(invocation.targets)
    extra = list(invocation.extra_targets) if invocation is not None else []
    return list(profile.targets) + extra


def verify_pairs(
    profile: ModelProfile, invocation: Invocation | None
) -> list[tuple[str, str]]:
    """(stage, template) pairs to verify: the invocation's `verify_networks`
    first, then the profile's verify networks in `("prepared", "solved")`
    order, or the invocation's `replace_verify_networks` in their place when
    set. The bundle's own entries lead because a method that declares a
    solved network of its own puts the study's answer there (a clean
    procurement variant beside the model's plain solve), and the settlement
    takes the first existing solved path as the scenario's network; behind
    the profile's generic head it would never be read. `collected` entries
    are recorded only, never asserted, by the post-run checkers.
    """
    base: list[tuple[str, str]]
    if invocation is not None and invocation.replace_verify_networks is not None:
        base = [(vn.stage, vn.path) for vn in invocation.replace_verify_networks]
    else:
        base = [
            (stage, profile.verify[stage])
            for stage in _VERIFY_STAGE_ORDER
            if stage in profile.verify
        ]
    extra = (
        [(vn.stage, vn.path) for vn in invocation.verify_networks]
        if invocation is not None
        else []
    )
    return extra + base
