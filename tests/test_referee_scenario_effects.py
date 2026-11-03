"""check_scenario_effects: did a scenario's changes reach its network, did
the CO2 cap bind, did the scenario differ from the reference at all?

Every network derives from the committed eur_mini.nc fixture (7 generators,
a binding `CO2Limit` of type primary_energy, an objective that survives the
netCDF round trip): a test loads it, edits the static frames and exports
the result, so no solve runs here.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.referee.bundle import (
    Bundle,
    ConfigChange,
    ConfigPayload,
    Iteration,
    Justification,
    Scenario,
    Trigger,
    VersionAnchor,
)
from pypsa_app.backend.referee.scenario_effects import (
    RELAYED_WARN_CODES,
    check_scenario_effects,
)
from pypsa_app.backend.referee.verdict import Verdict

pypsa = pytest.importorskip("pypsa")

FIXTURE = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"
SOLAR_FACTOR = "adjustments.electricity.factor.Generator.solar.capital_cost"


def _change(key: str, value: Any) -> ConfigChange:
    return ConfigChange(
        kind="config",
        payload=ConfigPayload(key=key, value=value),
        justified_by=Justification(
            book="generation_conversion",  # type: ignore[arg-type]
            card="wind",
            rung="L1",  # type: ignore[arg-type]
        ),
    )


def _bundle(
    scenario_changes: list[ConfigChange], common: list[ConfigChange] | None = None
) -> Bundle:
    return Bundle(
        schema_version="1",
        problem="test",
        model="pypsa-eur",
        version_anchor=VersionAnchor(ref="abc123", date="2026-01-01"),
        iterations=[
            Iteration(
                id=1,
                trigger=Trigger(kind="initial"),
                changes=list(common or []),
                scenarios=[
                    Scenario(name="reference", changes=[]),
                    Scenario(name="case", changes=scenario_changes),
                ],
            )
        ],
    )


_BASE: list[Any] = []


def _derive(path: Path, mutate: Callable[[Any], None] | None = None) -> Path:
    """The fixture network with `mutate` applied, exported to `path`. The
    fixture is read once per module and copied, a load costs seconds."""
    if not _BASE:
        _BASE.append(pypsa.Network(str(FIXTURE)))
    n = _BASE[0].copy()
    if mutate is not None:
        mutate(n)
    path.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(str(path))
    return path


def _scale_solar(factor: float) -> Callable[[Any], None]:
    def mutate(n: Any) -> None:
        mask = n.generators.carrier == "solar"
        n.generators.loc[mask, "capital_cost"] *= factor
        # A visible build, so the scenario is not a no-effect copy.
        n.generators.loc[mask, "p_nom_opt"] += 10.0

    return mutate


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def _msg(verdict: Verdict, code: str) -> str:
    return next(f.msg for f in verdict.findings if f.code == code)


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The untouched fixture as the set's reference, exported once."""
    return _derive(tmp_path_factory.mktemp("reference") / "solved_2040.nc")


def _check(
    bundle: Bundle, path: Path, reference: Path | None, stage: str = "solved"
) -> Verdict:
    return check_scenario_effects(
        bundle,
        "case" if reference is not None else "reference",
        path,
        stage,  # type: ignore[arg-type]
        reference_path=reference,
        reference_stage="solved" if reference is not None else None,
    )


# --- adjustments ------------------------------------------------------------


def test_a_factor_that_landed_passes(tmp_path: Path, reference: Path) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc", _scale_solar(1.1))

    verdict = _check(_bundle([_change(SOLAR_FACTOR, 1.1)]), case, reference)

    assert not verdict.failed
    assert "adjustment-applied" in _codes(verdict, "pass")
    assert "scenario-effect" in _codes(verdict, "pass")
    assert "scenario-no-effect" not in _codes(verdict, "warn")


def test_a_factor_the_network_does_not_show_fails(
    tmp_path: Path, reference: Path
) -> None:
    """The Spain study's solar case: the adjustment never reached the
    solver, so the scenario's network is the reference's."""
    case = _derive(tmp_path / "case" / "solved_2040.nc")

    verdict = _check(_bundle([_change(SOLAR_FACTOR, 1.1)]), case, reference)

    assert _codes(verdict, "fail") == ["adjustment-not-applied"]
    msg = _msg(verdict, "adjustment-not-applied")
    assert "factor 1.1 did not land" in msg
    assert "1x the reference" in msg
    assert "scenario-no-effect" in _codes(verdict, "warn")


def test_a_carrier_no_component_carries_fails(tmp_path: Path, reference: Path) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc")
    key = "adjustments.electricity.factor.Generator.geothermal.capital_cost"

    verdict = _check(_bundle([_change(key, 1.1)]), case, reference)

    assert "adjustment-not-applied" in _codes(verdict, "fail")
    assert "no Generator with carrier 'geothermal'" in _msg(
        verdict, "adjustment-not-applied"
    )


def test_an_absolute_value_is_read_off_the_network(
    tmp_path: Path, reference: Path
) -> None:
    def mutate(n: Any) -> None:
        n.generators.loc[n.generators.carrier == "solar", "p_nom_max"] = 500.0
        n.generators.loc[n.generators.carrier == "solar", "p_nom_opt"] += 10.0

    case = _derive(tmp_path / "case" / "solved_2040.nc", mutate)
    key = "adjustments.electricity.absolute.Generator.solar.p_nom_max"

    landed = _check(_bundle([_change(key, 500.0)]), case, reference)
    missed = _check(_bundle([_change(key, 700.0)]), case, reference)

    assert "adjustment-applied" in _codes(landed, "pass")
    assert "adjustment-not-applied" in _codes(missed, "fail")


def test_a_year_mapping_reads_the_horizon_off_the_file_name(
    tmp_path: Path, reference: Path
) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc", _scale_solar(1.1))
    unnamed = _derive(tmp_path / "case" / "solved.nc", _scale_solar(1.1))
    bundle = _bundle([_change(SOLAR_FACTOR, {2040: 1.1, 2050: 1.3})])

    named = _check(bundle, case, reference)
    nameless = _check(bundle, unnamed, reference)

    assert "adjustment-applied" in _codes(named, "pass")
    assert "adjustment-unverifiable" in _codes(nameless, "skip")
    assert not nameless.failed


def test_a_mapping_written_under_the_parent_key_flattens_like_the_gate(
    tmp_path: Path, reference: Path
) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc", _scale_solar(1.1))
    bundle = _bundle(
        [
            _change(
                "adjustments.electricity.factor",
                {"Generator": {"solar": {"capital_cost": 1.1}}},
            )
        ]
    )

    verdict = _check(bundle, case, reference)

    assert "adjustment-applied" in _codes(verdict, "pass")


def test_a_malformed_leaf_is_the_gates_to_refuse_not_this_checks(
    tmp_path: Path, reference: Path
) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc")
    swapped = _change(
        "adjustments.electricity.factor",
        {"Generator": {"capital_cost": {"solar": 1.1}}},
    )

    verdict = _check(_bundle([swapped]), case, reference)

    assert not [c for c in _codes(verdict, "fail") if c.startswith("adjustment")]
    assert "scenario-no-effect" in _codes(verdict, "warn")


# --- common changes against the reference -----------------------------------


def test_a_common_adjustment_with_a_target_in_the_reference_passes(
    reference: Path,
) -> None:
    bundle = _bundle([], common=[_change(SOLAR_FACTOR, 1.1)])

    verdict = _check(bundle, reference, None)

    assert not verdict.failed
    assert _codes(verdict, "warn") == []
    assert "adjustment-target" in _codes(verdict, "pass")
    assert "reference-scenario" in _codes(verdict, "skip")


def test_a_common_adjustment_no_component_carries_warns_on_the_reference(
    reference: Path,
) -> None:
    """The 2026-10-30 bundle: a common-change factor on a carrier no Link
    carries went unnoticed after the run, since only scenario changes were
    held to their networks."""
    key = "adjustments.sector.factor.Link.enhanced geothermal.capital_cost"
    bundle = _bundle([], common=[_change(key, 0.5)])

    verdict = _check(bundle, reference, None)

    assert not verdict.failed
    assert _codes(verdict, "warn") == ["adjustment-not-applied"]
    msg = _msg(verdict, "adjustment-not-applied")
    assert msg.startswith("1/0: Link.enhanced geothermal.capital_cost: ")
    assert "no Link with carrier 'enhanced geothermal'" in msg
    assert "adjustment-not-applied" in RELAYED_WARN_CODES


def test_common_adjustments_are_checked_on_the_reference_only(
    tmp_path: Path, reference: Path
) -> None:
    """A non-reference scenario is held to its own changes; the common
    changes were already held to the reference's network."""
    key = "adjustments.sector.factor.Link.enhanced geothermal.capital_cost"
    case = _derive(tmp_path / "case" / "solved_2040.nc", _scale_solar(1.1))
    bundle = _bundle([_change(SOLAR_FACTOR, 1.1)], common=[_change(key, 0.5)])

    verdict = _check(bundle, case, reference)

    assert not verdict.failed
    assert "adjustment-not-applied" not in _codes(verdict, "warn")
    assert "adjustment-applied" in _codes(verdict, "pass")


# --- the cap ----------------------------------------------------------------


def test_a_binding_cap_passes_with_its_numbers(reference: Path) -> None:
    verdict = _check(_bundle([]), reference, None)

    assert "cap-binding" in _codes(verdict, "pass")
    msg = _msg(verdict, "cap-binding")
    assert "0.01 Mt binds at 981.56 EUR/t" in msg
    assert "reference-scenario" in _codes(verdict, "skip")
    assert not verdict.failed


def test_a_slack_cap_warns_with_the_cap_and_the_emissions(tmp_path: Path) -> None:
    def mutate(n: Any) -> None:
        n.global_constraints.loc["CO2Limit", ["constant", "mu"]] = [1e6, 0.0]

    slack = _derive(tmp_path / "reference" / "solved_2040.nc", mutate)

    verdict = _check(_bundle([]), slack, None)

    assert _codes(verdict, "warn") == ["cap-not-binding"]
    msg = _msg(verdict, "cap-not-binding")
    assert "the cap of 1.00 Mt does not bind" in msg
    assert "the system emits 0.01 Mt" in msg


def test_a_zero_dual_with_emissions_at_the_cap_still_counts_as_binding(
    tmp_path: Path,
) -> None:
    """A degenerate dual (the solver reports zero though the cap is met
    exactly) is not reported as slack."""

    def mutate(n: Any) -> None:
        n.global_constraints.loc["CO2Limit", "mu"] = 0.0

    tight = _derive(tmp_path / "reference" / "solved_2040.nc", mutate)

    verdict = _check(_bundle([]), tight, None)

    assert "cap-binding" in _codes(verdict, "pass")


def test_a_network_without_a_cap_skips(tmp_path: Path) -> None:
    def mutate(n: Any) -> None:
        n.remove("GlobalConstraint", "CO2Limit")

    uncapped = _derive(tmp_path / "reference" / "solved_2040.nc", mutate)

    verdict = _check(_bundle([]), uncapped, None)

    assert "no-cap" in _codes(verdict, "skip")


# --- no effect --------------------------------------------------------------


def test_a_copy_of_the_reference_warns_no_effect(
    tmp_path: Path, reference: Path
) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc")
    bundle = _bundle([_change("co2_budget.upper", {2040: 0.2})])

    verdict = _check(bundle, case, reference)

    assert _codes(verdict, "warn") == ["scenario-no-effect"]
    assert "solved like the reference" in _msg(verdict, "scenario-no-effect")
    assert not verdict.failed


def test_a_capacity_move_is_an_effect(tmp_path: Path, reference: Path) -> None:
    def mutate(n: Any) -> None:
        n.generators.loc[n.generators.carrier == "onwind", "p_nom_opt"] += 5.0

    case = _derive(tmp_path / "case" / "solved_2040.nc", mutate)
    bundle = _bundle([_change("co2_budget.upper", {2040: 0.2})])

    verdict = _check(bundle, case, reference)

    assert "scenario-effect" in _codes(verdict, "pass")
    assert "scenario-no-effect" not in _codes(verdict, "warn")


def test_the_no_effect_check_needs_two_solved_networks(
    tmp_path: Path, reference: Path
) -> None:
    case = _derive(tmp_path / "case" / "prepared_2040.nc", _scale_solar(1.1))

    verdict = _check(_bundle([_change(SOLAR_FACTOR, 1.1)]), case, reference, "prepared")

    assert "not-solved" in _codes(verdict, "skip")
    assert "adjustment-applied" in _codes(verdict, "pass")


# --- scope and failure modes -----------------------------------------------


def test_a_scenario_without_changes_or_outside_the_set_skips(
    tmp_path: Path, reference: Path
) -> None:
    case = _derive(tmp_path / "case" / "solved_2040.nc")

    no_changes = _check(_bundle([]), case, reference)
    unknown = check_scenario_effects(
        _bundle([]),
        "nobody",
        case,
        "solved",
        reference_path=reference,
        reference_stage="solved",
    )

    assert "scenario-no-changes" in _codes(no_changes, "skip")
    assert "scenario-unknown" in _codes(unknown, "skip")
    assert "scenario-no-effect" not in _codes(no_changes, "warn")


def test_an_unreadable_network_is_a_finding_not_a_raise(
    tmp_path: Path, reference: Path
) -> None:
    broken = tmp_path / "case" / "solved_2040.nc"
    broken.parent.mkdir()
    broken.write_bytes(b"not a network")

    verdict = _check(_bundle([_change(SOLAR_FACTOR, 1.1)]), broken, reference)

    assert _codes(verdict, "fail") == ["effects-error"]
