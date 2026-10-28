"""The frame check: a bundle's study-frame keys against the specs.

A study's frame (countries, foresight, horizons, node count, time step, the
emissions cap) goes into the bundle as ordinary config changes, and each of
them cites the specs key the user settled instead of a carrier card:
`justified_by: {book: specs, card: <specs key>, rung: L0}`. This check
holds the two artifacts to each other. A frame change's value must agree
with the specs' settled value, a settled frame key must appear in the
bundle, and a frame key can never hide behind a carrier citation. Scenario
changes are where a frame value legitimately differs (two caps compared,
two node counts), so there the citation is checked but not the value; the
keys pypsa-eur fixes for a whole submission (foresight, the horizons) are
refused earlier, by check_bundle. A key
settled to "all" (every country the model covers) is the model default: it
needs no change and forbids one. The emissions target and the carbon price
are the two keys where null is a model default that cuts both ways:
pypsa-eur ships a cap, so an uncapped run (null) has to set
`co2_budget.upper: null` itself; it ships no price, so a null carbon price
needs no change and forbids one under `costs.emission_prices.*`.

Pure: a parsed bundle and the specs' settled values in, a Verdict out.
Findings are client-facing and path-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.referee.bundle import (
    Bundle,
    ConfigChange,
    effective_scenarios,
    fold,
    fold_scenario,
    scenario_iteration_id,
)
from pypsa_app.backend.referee.citations import SPECS_BOOK
from pypsa_app.backend.referee.specs import ELECTRICITY_ONLY, SECTORS, is_all
from pypsa_app.backend.referee.verdict import Verdict

if TYPE_CHECKING:
    from collections.abc import Callable


def _eq(_key: str, settled: Any, value: Any) -> bool:
    return bool(settled == value)


def _same_countries(_key: str, settled: Any, value: Any) -> bool:
    """The bundle's country list is the settled list, as a set.

    A settled "all" is the model default and takes no change at all, so any
    explicit list disagrees with it.
    """
    if is_all(settled):
        return False
    return (
        isinstance(value, list)
        and isinstance(settled, list)
        and set(value) == set(settled)
    )


def _horizons(_key: str, settled: Any, value: Any) -> bool:
    """pypsa-eur accepts a scalar year where the specs holds a list."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = [value]
    return bool(settled == value)


def _averaging(_key: str, settled: Any, value: Any) -> bool:
    """`hourly` is the model's native resolution, `averaging: false`."""
    if settled == "hourly":
        return value is False
    return isinstance(value, str) and value.strip().lower() == str(settled).lower()


# pypsa-eur's sector switches: the master `sector.enabled` plus one per sector.
_SECTOR_KEYS: tuple[str, ...] = tuple(f"sector.{t}" for t in ("enabled", *SECTORS))


def _sector_toggle(key: str, settled: Any, value: Any) -> bool:
    """Each `sector.<toggle>` follows the settled list.

    Power only (["electricity"]) switches `sector.enabled` off and every other
    toggle may only be off too; a list of sectors keeps `enabled` on and sets
    each toggle to whether its sector is in the list. A settled "all" is the
    model default and takes no change.
    """
    if is_all(settled) or not isinstance(settled, list):
        return False
    toggle = key.removeprefix("sector.")
    if settled == [ELECTRICITY_ONLY]:
        expected = False
    else:
        expected = toggle == "enabled" or toggle in settled
    return value is expected


# The toggles pypsa-eur's 1990 CO2 baseline follows
# (scripts/prepare_sector_network.py:determine_emission_sectors): it never
# reads sector.enabled, so an electricity-only run that leaves these at their
# shipped `true` is capped against economy-wide emissions.
_BASELINE_SECTOR_KEYS: tuple[str, ...] = tuple(
    f"sector.{t}" for t in ("transport", "heating", "industry", "agriculture")
)


def _sectors_needed(settled: Any) -> tuple[str, ...]:
    """The toggles a narrowed sector list has to set explicitly: every one
    for a sector subset; for electricity-only, `sector.enabled` plus the
    four the CO2 baseline is built from, so the cap is power-only too."""
    if settled == [ELECTRICITY_ONLY]:
        return ("sector.enabled", *_BASELINE_SECTOR_KEYS)
    return _SECTOR_KEYS


_CO2_UPPER = "co2_budget.upper"


def _fractions(mapping: Any) -> dict[int, float] | None:
    """A year-to-fraction mapping normalised for comparison, None if malformed."""
    if not isinstance(mapping, dict):
        return None
    try:
        return {int(year): float(fraction) for year, fraction in mapping.items()}
    except (TypeError, ValueError):
        return None


def _co2_upper(key: str, settled: Any, value: Any) -> bool:
    """`co2_budget.upper` carries the settled cap.

    The whole mapping, planning year to fraction of 1990, or null for an
    uncapped run; a per-year leaf agrees when the settled mapping holds that
    year at that value. The other `co2_budget.*` keys (relative,
    emissions_scope, lower) are presence-only.
    """
    if key == _CO2_UPPER:
        if settled is None or value is None:
            return settled is None and value is None
        return _fractions(settled) == _fractions(value)
    if key.startswith(_CO2_UPPER + "."):
        year = key.removeprefix(_CO2_UPPER + ".")
        fractions = _fractions(settled)
        if fractions is None or not year.isdigit() or int(year) not in fractions:
            return False
        return isinstance(value, int | float) and fractions[int(year)] == float(value)
    return True


def _co2_needed(_settled: Any) -> tuple[str, ...]:
    return (_CO2_UPPER,)


_PRICE_ENABLE = "costs.emission_prices.enable"
_PRICE_CO2 = "costs.emission_prices.co2"


def _emission_price(key: str, settled: Any, value: Any) -> bool:
    """`costs.emission_prices.*` carries the settled carbon price.

    A settled null is the model default (no price) and takes no change at
    all. Otherwise `enable` is true, `co2` is the whole mapping, planning
    year to EUR/tCO2, or a scalar where the settled mapping holds one year
    at that value; a per-year leaf agrees when the settled mapping holds
    that year at that value. The other keys (dynamic, rolling_window) are
    presence-only.
    """
    if settled is None:
        return False
    if key == _PRICE_ENABLE:
        return value is True
    prices = _fractions(settled)
    if prices is None:
        return False
    if key == _PRICE_CO2:
        return _same_prices(prices, value)
    if key.startswith(_PRICE_CO2 + "."):
        return _same_year_price(prices, key.removeprefix(_PRICE_CO2 + "."), value)
    return True


def _same_prices(prices: dict[int, float], value: Any) -> bool:
    """The whole mapping, or a scalar standing for a one-year mapping."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return len(prices) == 1 and next(iter(prices.values())) == float(value)
    return _fractions(value) == prices


def _same_year_price(prices: dict[int, float], year: str, value: Any) -> bool:
    if not year.isdigit() or int(year) not in prices:
        return False
    return isinstance(value, int | float) and prices[int(year)] == float(value)


def _price_needed(_settled: Any) -> tuple[str, ...]:
    return (_PRICE_ENABLE, _PRICE_CO2)


@dataclass(frozen=True)
class FrameSpec:
    """One specs key and the config keys it governs.

    A `config_keys` entry ending in "." governs every key under that prefix.
    `agree(key, settled, value)` compares the settled value with a change's
    value for one governed config key; None means the key is settled-only
    (its presence is checked, its value is not comparable). `required` says
    a settled specs key must appear as a change in the bundle, except
    when `required_unless` holds for the settled value: that value is the
    model default and the key stays unset. `needed`, when set, names the
    config keys a settled value has to set one by one (every sector toggle),
    instead of any one governed key satisfying the requirement.
    `null_needs_change` makes a settled null a value the bundle has to set
    too, where the model ships a non-null default.
    """

    specs_key: str
    config_keys: tuple[str, ...]
    agree: Callable[[str, Any, Any], bool] | None
    required: bool
    required_unless: Callable[[Any], bool] | None = None
    needed: Callable[[Any], tuple[str, ...]] | None = None
    null_needs_change: bool = False

    def is_default(self, settled: Any) -> bool:
        """True when the settled value means "leave the config at its default"."""
        return self.required_unless is not None and self.required_unless(settled)

    def governs(self, key: str) -> bool:
        return any(
            key.startswith(ck) if ck.endswith(".") else key == ck
            for ck in self.config_keys
        )


FRAME_KEYS: tuple[FrameSpec, ...] = (
    FrameSpec(
        "countries",
        ("countries",),
        _same_countries,
        required=True,
        required_unless=is_all,
    ),
    FrameSpec("foresight", ("foresight",), _eq, required=True),
    FrameSpec("planning_horizons", ("planning_horizons",), _horizons, required=True),
    FrameSpec(
        "spatial_resolution",
        ("clustering.cluster_network.n_clusters",),
        _eq,
        required=True,
    ),
    FrameSpec(
        "temporal_resolution",
        ("clustering.temporal.averaging",),
        _averaging,
        required=True,
    ),
    FrameSpec(
        "emissions_target",
        ("co2_budget.",),
        _co2_upper,
        required=True,
        needed=_co2_needed,
        null_needs_change=True,
    ),
    FrameSpec(
        "carbon_price",
        ("costs.emission_prices.",),
        _emission_price,
        required=True,
        required_unless=lambda settled: settled is None,
        needed=_price_needed,
    ),
    # Settled-only and never required: an accepted default gets no specs
    # entry, and only a changed value becomes a costs.* change citing it.
    FrameSpec(
        "assumptions",
        ("costs.overwrites", "costs.capital_cost", "costs.marginal_cost"),
        None,
        required=False,
    ),
    FrameSpec(
        "sectors",
        _SECTOR_KEYS,
        _sector_toggle,
        required=True,
        required_unless=is_all,
        needed=_sectors_needed,
    ),
)

_BY_SPECS_KEY: dict[str, FrameSpec] = {spec.specs_key: spec for spec in FRAME_KEYS}


def governing_spec(key: str) -> FrameSpec | None:
    """The frame spec that governs a config key, or None for a lever."""
    for spec in FRAME_KEYS:
        if spec.governs(key):
            return spec
    return None


def _check_change(
    addr: str,
    change: ConfigChange,
    specs: dict[str, Any],
    verdict: Verdict,
    *,
    compare: bool,
) -> None:
    key = change.payload.key
    jb = change.justified_by
    governing = governing_spec(key)

    if jb.book != SPECS_BOOK:
        if governing is not None:
            verdict.fail(
                "frame-not-specs",
                f"{addr}: '{key}' is a study-frame key, cite "
                f"{{book: specs, card: {governing.specs_key}}}",
            )
        return

    spec = _BY_SPECS_KEY.get(jb.card)
    if spec is None:
        verdict.fail(
            "frame-key-mismatch",
            f"{addr}: '{jb.card}' is not a frame key (frame keys: "
            + ", ".join(_BY_SPECS_KEY)
            + ")",
        )
        return
    if not spec.governs(key):
        verdict.fail(
            "frame-key-mismatch",
            f"{addr}: '{key}' is not governed by specs key '{spec.specs_key}' "
            f"(governs: {', '.join(spec.config_keys)})",
        )
        return
    if spec.specs_key not in specs:
        verdict.fail(
            "specs-key-unsettled",
            f"{addr}: cites specs key '{spec.specs_key}' which is not settled",
        )
        return

    settled = specs[spec.specs_key]
    if spec.agree is None:
        if settled is None:
            verdict.fail(
                "frame-mismatch",
                f"{addr}: '{key}' is set but the specs settles no {spec.specs_key}",
            )
        else:
            verdict.ok("frame-ok", f"{addr}: '{key}' under {spec.specs_key}")
        return
    if not compare:
        verdict.ok("frame-ok", f"{addr}: '{key}' varies in this scenario")
        return
    if spec.agree(key, settled, change.payload.value):
        verdict.ok("frame-ok", f"{addr}: '{key}' agrees with {spec.specs_key}")
    elif spec.is_default(settled):
        verdict.fail(
            "frame-mismatch",
            f"{addr}: '{key}' is set but the specs settles "
            f"{spec.specs_key} = {settled!r}, the model default -- leave "
            f"'{key}' unset",
        )
    else:
        verdict.fail(
            "frame-mismatch",
            f"{addr}: '{key}' is {change.payload.value!r} but the specs "
            f"settles {spec.specs_key} = {settled!r}",
        )


def _check_missing(
    common: list[tuple[str, ConfigChange]], specs: dict[str, Any], verdict: Verdict
) -> None:
    for spec in FRAME_KEYS:
        if not spec.required or spec.specs_key not in specs:
            continue
        settled = specs[spec.specs_key]
        if settled is None and not spec.null_needs_change:
            continue  # an explicit absence needs no change
        if spec.is_default(settled):
            continue  # the model default needs no change
        if spec.needed is not None:
            set_keys = {change.payload.key for _addr, change in common}
            for key in spec.needed(settled):
                if key not in set_keys:
                    verdict.fail(
                        "frame-missing",
                        f"specs settles {spec.specs_key} = {settled!r} but no "
                        f"config change sets {key} -- every key a settled "
                        f"{spec.specs_key} implies goes through the bundle",
                    )
            continue
        if any(spec.governs(change.payload.key) for _addr, change in common):
            continue
        verdict.fail(
            "frame-missing",
            f"specs settles {spec.specs_key} = {settled!r} but no config "
            f"change sets {' or '.join(spec.config_keys)} -- every frame key "
            "goes through the bundle",
        )


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _scenario_names(value: Any) -> list[str]:
    """The specs' scenarios key lists {name, varies} cases, reference first."""
    if not isinstance(value, list):
        return []
    return [
        str(case["name"]) for case in value if isinstance(case, dict) and "name" in case
    ]


def check_frame(bundle: Bundle, specs: dict[str, Any]) -> Verdict:
    """Hold the bundle's frame changes, scenarios and methods to the specs."""
    verdict = Verdict(checker="frame")

    common = [(a, c) for a, c in fold(bundle) if isinstance(c, ConfigChange)]
    for addr, change in common:
        _check_change(addr, change, specs, verdict, compare=True)
    _check_missing(common, specs, verdict)

    scenarios = effective_scenarios(bundle)
    iteration_id = scenario_iteration_id(bundle)
    for scenario in scenarios:
        for addr, change in fold_scenario(iteration_id, scenario):
            _check_change(addr, change, specs, verdict, compare=False)

    declared = [scenario.name for scenario in scenarios]
    settled_scenarios = _scenario_names(specs.get("scenarios"))
    if declared != settled_scenarios:
        verdict.fail(
            "scenarios-mismatch",
            f"bundle declares scenarios {declared} but the specs settles "
            f"{settled_scenarios} -- the bundle names the specs' cases in "
            f"its order, reference first",
        )
    elif declared:
        verdict.ok("scenarios-ok", f"scenarios {declared}")

    settled_methods = _as_list(specs.get("methods"))
    if sorted(bundle.methods) != sorted(settled_methods):
        verdict.fail(
            "methods-mismatch",
            f"bundle cites methods {bundle.methods} but the specs settles "
            f"{settled_methods}",
        )
    elif bundle.methods:
        verdict.ok("methods-ok", f"methods {bundle.methods}")

    return verdict
