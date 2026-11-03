"""The scenario-effects check: did a scenario's own changes reach its
network, and did the study's CO2 cap bind?

The gate reads config; this reads the networks a submission produced, so
it is the one check that notices a change the model accepted and then
ignored. Three checks, each against the scenario's picked network and,
where one exists, the reference's (the first scenario of the set):

- `adjustment-not-applied` (fail): an `adjustments.*.factor` or
  `.absolute` leaf in the scenario's changes, flattened the way the gate
  does, must show in the component attribute (the scenario's value over
  the reference's equals the factor, or equals the absolute value). No
  component with that carrier is a fail too: pypsa-eur skips such a change
  without a word.
- `adjustment-not-applied` (warn): the same leaves in the bundle's common
  changes, held to the reference scenario's own network. There is no
  baseline to read a factor off, so only the target has to exist: a
  component carrying the attribute, with rows of that carrier.
- `cap-not-binding` (warn): a `CO2Limit*` global constraint whose dual is
  zero and, for the electricity-only `primary_energy` type, whose realised
  emissions sit below the constant. A slack cap is a legitimate result,
  but the agents have to say so instead of reporting a target met.
- `scenario-no-effect` (warn): a solved scenario whose objective and
  optimised capacities equal the reference's within tolerance, whatever it
  tried to change.

Pure: bundle, scenario name, network paths and stages in, verdict out.
A pypsa error in any check records `effects-error` instead of raising, so
settlement never turns into an infra-error over a check.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.referee.bundle import (
    Bundle,
    ConfigChange,
    effective_scenarios,
    fold,
    fold_scenario,
    scenario_iteration_id,
)
from pypsa_app.backend.referee.config_semantics import (
    ADJUSTMENT_MODES,
    ADJUSTMENTS_KEY,
    STATIC_ATTRS,
    flatten_leaves,
)
from pypsa_app.backend.referee.network_asserts import (
    NetworkStage,
    import_pypsa_stack,
)
from pypsa_app.backend.referee.verdict import Verdict

if TYPE_CHECKING:
    from pathlib import Path
    from types import ModuleType

# The warn codes the settlement relays into the resume message.
RELAYED_WARN_CODES: frozenset[str] = frozenset(
    ("cap-not-binding", "scenario-no-effect", "effects-error", "adjustment-not-applied")
)

CO2_CONSTRAINT_PREFIX = "CO2Limit"
# A dual this close to zero means the constraint did not bind.
_MU_ATOL = 1e-3
# Realised emissions below this share of the cap confirm the slack.
_SLACK_SHARE = 0.99
# A scenario within these of the reference changed nothing the solver saw.
_OBJECTIVE_RTOL = 1e-4
_CAPACITY_ATOL_MW = 1.0
# Relative tolerance on a factor or absolute value having landed.
_LANDED_RTOL = 1e-6
_T_PER_MT = 1e6
_YEAR_IN_NAME = re.compile(r"_(\d{4})\b")
_OPT_ATTRS: tuple[tuple[str, str], ...] = (
    ("Generator", "p_nom_opt"),
    ("Link", "p_nom_opt"),
    ("StorageUnit", "p_nom_opt"),
    ("Line", "s_nom_opt"),
    ("Store", "e_nom_opt"),
)
# adjustments.<block>.<mode>.<Component>.<carrier>.<attribute>
_LEAF_SEGMENTS = 6


def _scenario_changes(
    bundle: Bundle, name: str
) -> list[tuple[str, ConfigChange]] | None:
    """The named scenario's effective config changes, None when the set
    does not hold it."""
    for scenario in effective_scenarios(bundle):
        if scenario.name == name:
            return fold_scenario(scenario_iteration_id(bundle), scenario)
    return None


def _common_changes(bundle: Bundle) -> list[tuple[str, ConfigChange]]:
    """The bundle's common config changes: what every scenario applies."""
    return [(addr, c) for addr, c in fold(bundle) if isinstance(c, ConfigChange)]


def _adjustment_leaves(
    changes: list[tuple[str, ConfigChange]],
) -> list[tuple[str, str, str, str, str, Any]]:
    """Every well-formed adjustment leaf: (addr, mode, component, carrier,
    attribute, value). Malformed ones are the gate's to refuse."""
    out: list[tuple[str, str, str, str, str, Any]] = []
    for addr, change in changes:
        key = change.payload.key
        if key.split(".", 1)[0] != ADJUSTMENTS_KEY:
            continue
        for leaf, value in flatten_leaves(key, change.payload.value):
            parts = leaf.split(".")
            if len(parts) != _LEAF_SEGMENTS or parts[2] not in ADJUSTMENT_MODES:
                continue
            _, _block, mode, component, carrier, attribute = parts
            if attribute in STATIC_ATTRS.get(component, frozenset()):
                out.append((addr, mode, component, carrier, attribute, value))
    return out


def _value_for(value: Any, path: Path) -> float | None:
    """A leaf's number, or its entry for the horizon in the network's file
    name when it is a `{year: number}` mapping; None when undecidable."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, dict):
        match = _YEAR_IN_NAME.search(path.stem)
        if match is None:
            return None
        year = match.group(1)
        hit = value.get(int(year), value.get(year))
        return float(hit) if isinstance(hit, int | float) else None
    return None


def _missing_target(n: Any, component: str, carrier: str, attribute: str) -> str | None:
    """Why the network holds nothing for an adjustment to land on, or None."""
    static = n.static(component)
    if attribute not in static.columns:
        return f"{component} carries no '{attribute}' column"
    if static.index[static.carrier == carrier].empty:
        return (
            f"no {component} with carrier '{carrier}' in the network -- "
            "pypsa-eur skips the change without a word"
        )
    return None


def _check_common_adjustments(
    n: Any, changes: list[tuple[str, ConfigChange]], verdict: Verdict
) -> None:
    """The common changes' adjustments against the reference's network: the
    target has to exist, which is all a network without a baseline shows."""
    for addr, _mode, component, carrier, attribute, _raw in _adjustment_leaves(changes):
        label = f"{addr}: {component}.{carrier}.{attribute}"
        missing = _missing_target(n, component, carrier, attribute)
        if missing is None:
            verdict.ok(
                "adjustment-target",
                f"{label}: the reference network carries the {component}(s) "
                "the common change adjusts",
            )
        else:
            verdict.warn("adjustment-not-applied", f"{label}: {missing}")


def _check_adjustments(
    n: Any,
    ref: Any,
    path: Path,
    changes: list[tuple[str, ConfigChange]],
    np: ModuleType,
    verdict: Verdict,
) -> None:
    for addr, mode, component, carrier, attribute, raw in _adjustment_leaves(changes):
        label = f"{addr}: {component}.{carrier}.{attribute}"
        target = _value_for(raw, path)
        if target is None:
            verdict.skip(
                "adjustment-unverifiable",
                f"{label}: no value for this network's horizon in {raw!r}",
            )
            continue
        missing = _missing_target(n, component, carrier, attribute)
        if missing is not None:
            verdict.fail("adjustment-not-applied", f"{label}: {missing}")
            continue
        static, ref_static = n.static(component), ref.static(component)
        rows = static.index[static.carrier == carrier]
        values = static.loc[rows, attribute].astype(float)
        if mode == "absolute":
            landed = bool(np.allclose(values, target, rtol=_LANDED_RTOL))
            seen = f"{values.iloc[0]:g}"
        else:
            shared = rows.intersection(ref_static.index)
            base = ref_static.loc[shared, attribute].astype(float)
            nonzero = base.index[base != 0]
            if nonzero.empty:
                verdict.skip(
                    "adjustment-unverifiable",
                    f"{label}: the reference's values are zero, no ratio to read",
                )
                continue
            ratio = values.loc[nonzero] / base.loc[nonzero]
            landed = bool(np.allclose(ratio, target, rtol=_LANDED_RTOL))
            seen = f"{ratio.iloc[0]:g}x the reference"
        if landed:
            verdict.ok("adjustment-applied", f"{label}: {mode} {target:g} landed")
        else:
            verdict.fail(
                "adjustment-not-applied",
                f"{label}: {mode} {target:g} did not land, the network shows "
                f"{seen} -- the change never reached the solver",
            )


def _emissions(n: Any) -> float | None:
    """Realised generator CO2 in tonnes over the weighted snapshots, the
    quantity a `primary_energy` constraint bounds; None without dispatch."""
    gens = n.static("Generator")
    if gens.empty or "p" not in n.generators_t or n.generators_t.p.empty:
        return None
    weights = n.snapshot_weightings["objective"]
    energy = n.generators_t.p.mul(weights, axis=0).sum()
    intensity = gens.carrier.map(n.carriers.co2_emissions).fillna(0.0)
    return float((energy / gens.efficiency * intensity).sum())


def _check_cap(n: Any, verdict: Verdict) -> None:
    glc = n.static("GlobalConstraint")
    caps = glc[glc.index.astype(str).str.startswith(CO2_CONSTRAINT_PREFIX)]
    if caps.empty:
        verdict.skip("no-cap", "no CO2Limit global constraint in the network")
        return
    emitted = _emissions(n) if (caps.type == "primary_energy").any() else None
    for name, row in caps.iterrows():
        constant = float(row["constant"])
        mu = float(row["mu"]) if row.get("mu") == row.get("mu") else 0.0
        binds = abs(mu) >= _MU_ATOL
        slack = ""
        if row["type"] == "primary_energy" and emitted is not None:
            if emitted >= _SLACK_SHARE * constant:
                binds = True
            slack = f", the system emits {emitted / _T_PER_MT:.2f} Mt"
        if binds:
            verdict.ok(
                "cap-binding",
                f"{name}: {constant / _T_PER_MT:.2f} Mt binds at "
                f"{abs(mu):.2f} EUR/t{slack}",
            )
        else:
            verdict.warn(
                "cap-not-binding",
                f"{name}: the cap of {constant / _T_PER_MT:.2f} Mt does not bind "
                f"(shadow price {abs(mu):.3g} EUR/t{slack}) -- the result is "
                "the least-cost system without it",
            )


def _max_capacity_delta(n: Any, ref: Any, pd: ModuleType) -> float:
    worst = 0.0
    for component, attribute in _OPT_ATTRS:
        a, b = n.static(component), ref.static(component)
        if attribute not in a.columns or attribute not in b.columns:
            continue
        joined = pd.concat([a[attribute], b[attribute]], axis=1).fillna(0.0)
        if joined.empty:
            continue
        worst = max(worst, float((joined.iloc[:, 0] - joined.iloc[:, 1]).abs().max()))
    return worst


def _check_no_effect(n: Any, ref: Any, pd: ModuleType, verdict: Verdict) -> None:
    objective, ref_objective = n.objective, ref.objective
    if objective is None or ref_objective is None:
        verdict.skip("objective-missing", "a network carries no objective")
        return
    delta = abs(objective - ref_objective)
    rel = delta / abs(ref_objective) if ref_objective else float("inf")
    capacity = _max_capacity_delta(n, ref, pd)
    if rel <= _OBJECTIVE_RTOL and capacity < _CAPACITY_ATOL_MW:
        verdict.warn(
            "scenario-no-effect",
            f"solved like the reference: objective within {rel:.1e} "
            f"({delta:.3g} EUR) and no capacity moves by {_CAPACITY_ATOL_MW:g} MW "
            f"(largest {capacity:.3g} MW) -- its changes did not reach the "
            "solver or do not bind",
        )
    else:
        verdict.ok(
            "scenario-effect",
            f"differs from the reference: objective by {rel:.2e}, largest "
            f"capacity move {capacity:.3g} MW",
        )


def _load(pypsa: ModuleType, path: Path, verdict: Verdict) -> Any | None:
    try:
        return pypsa.Network(str(path))
    except Exception as e:  # noqa: BLE001 recorded in the verdict, not logged
        verdict.fail("effects-error", f"{path.name}: {type(e).__name__}: {e}")
        return None


def check_scenario_effects(
    bundle: Bundle,
    name: str,
    network_path: Path,
    stage: NetworkStage,
    *,
    reference_path: Path | None,
    reference_stage: NetworkStage | None,
) -> Verdict:
    """Hold one scenario's network to its own changes and to its CO2 cap.
    `reference_path` None means the scenario is the reference itself: the
    cap check runs, and the common changes' adjustments are held to its
    network. Pure: paths and bundle in, verdict out."""
    verdict = Verdict(checker="scenario-effects")
    modules = import_pypsa_stack(verdict)
    if modules is None:
        return verdict
    pypsa, np, pd = modules
    n = _load(pypsa, network_path, verdict)
    if n is None:
        return verdict
    _guarded(verdict, "cap", lambda: _check_cap(n, verdict))

    if reference_path is None:
        common = _common_changes(bundle)
        _guarded(
            verdict,
            "common adjustments",
            lambda: _check_common_adjustments(n, common, verdict),
        )
        verdict.skip("reference-scenario", f"{name} is the reference")
        return verdict
    changes = _scenario_changes(bundle, name)
    if changes is None:
        verdict.skip("scenario-unknown", f"{name} is not in the bundle's set")
    elif not changes:
        verdict.skip("scenario-no-changes", f"{name} declares no changes of its own")
    elif (ref := _load(pypsa, reference_path, verdict)) is not None:
        _guarded(
            verdict,
            "adjustments",
            lambda: _check_adjustments(n, ref, network_path, changes, np, verdict),
        )
        if stage == "solved" and reference_stage == "solved":
            _guarded(verdict, "effect", lambda: _check_no_effect(n, ref, pd, verdict))
        else:
            verdict.skip("not-solved", "the no-effect check needs two solved networks")
    return verdict


def _guarded(verdict: Verdict, what: str, run: Any) -> None:
    try:
        run()
    except Exception as e:  # noqa: BLE001 recorded in the verdict, not logged
        verdict.fail("effects-error", f"{what} check raised {type(e).__name__}: {e}")
