"""check_frame: a bundle's study-frame changes held to the specs."""

from typing import Any

from pypsa_app.backend.referee.bundle import Bundle
from pypsa_app.backend.referee.frame import check_frame, governing_spec
from pypsa_app.backend.referee.verdict import Verdict

SPECS: dict[str, Any] = {
    "question": "q",
    "model": "pypsa-eur",
    "countries": ["DE", "AT"],
    "sectors": "all",
    "foresight": "overnight",
    "planning_horizons": [2040],
    "spatial_resolution": 5,
    "temporal_resolution": "168h",
    "emissions_target": None,
    "extraction": "system cost",
}


def _change(key: str, value: Any, book: str, card: str, rung: str = "L1") -> dict:
    return {
        "kind": "config",
        "payload": {"key": key, "value": value},
        "justified_by": {"book": book, "card": card, "rung": rung},
    }


def _frame(key: str, value: Any, specs_key: str) -> dict:
    return _change(key, value, "specs", specs_key, "L0")


FRAME = [
    _frame("countries", ["AT", "DE"], "countries"),
    _frame("foresight", "overnight", "foresight"),
    _frame("planning_horizons", [2040], "planning_horizons"),
    _frame("clustering.cluster_network.n_clusters", 5, "spatial_resolution"),
    _frame("clustering.temporal.averaging", "168h", "temporal_resolution"),
    _frame("co2_budget.upper", None, "emissions_target"),
]
LEVER = _change(
    "renewable.onwind.capacity_per_sqkm", 4.0, "generation_conversion", "wind"
)


def _bundle(
    changes: list[dict],
    *,
    scenarios: list[dict] | None = None,
    methods: list[str] | None = None,
) -> Bundle:
    return Bundle.model_validate(
        {
            "schema_version": "1",
            "problem": "p",
            "model": "pypsa-eur",
            "version_anchor": {"ref": "abc", "date": "2026-01-01"},
            "methods": methods or [],
            "iterations": [
                {
                    "id": 1,
                    "trigger": {"kind": "initial"},
                    "changes": changes,
                    "scenarios": scenarios or [],
                }
            ],
        }
    )


def _codes(verdict: Verdict, level: str = "fail") -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_a_complete_frame_passes() -> None:
    verdict = check_frame(_bundle([*FRAME, LEVER]), SPECS)

    assert not verdict.failed
    assert _codes(verdict, "pass").count("frame-ok") == 6


def test_frame_missing_names_the_specs_key() -> None:
    verdict = check_frame(_bundle([LEVER]), SPECS)

    fails = [f for f in verdict.findings if f.code == "frame-missing"]
    assert len(fails) == 6
    assert any("spatial_resolution = 5" in f.msg for f in fails)


def _without_cap() -> list[dict]:
    return [c for c in FRAME if not c["payload"]["key"].startswith("co2_budget")]


def _cap(value: Any, key: str = "co2_budget.upper") -> dict:
    return _frame(key, value, "emissions_target")


def test_an_uncapped_run_sets_co2_budget_upper_null_itself() -> None:
    missing = check_frame(_bundle(_without_cap()), SPECS)
    capped = check_frame(_bundle([*_without_cap(), _cap({2040: 0.2})]), SPECS)

    fails = [f for f in missing.findings if f.code == "frame-missing"]
    assert [f for f in fails if "co2_budget.upper" in f.msg]
    assert "frame-mismatch" in _codes(capped)
    assert not check_frame(_bundle(FRAME), SPECS).failed


def test_a_settled_cap_must_match_the_bundles_mapping() -> None:
    specs = {**SPECS, "emissions_target": {2040: 0.2}}

    missing = check_frame(_bundle(_without_cap()), specs)
    null = check_frame(_bundle(FRAME), specs)
    same = check_frame(_bundle([*_without_cap(), _cap({"2040": 0.2})]), specs)
    other = check_frame(_bundle([*_without_cap(), _cap({2040: 0.1})]), specs)
    leaf = check_frame(
        _bundle([*_without_cap(), _cap(0.2, "co2_budget.upper.2040")]), specs
    )
    wrong_leaf = check_frame(
        _bundle([*_without_cap(), _cap(0.2, "co2_budget.upper.2050")]), specs
    )
    relative = _cap(value=True, key="co2_budget.relative")
    flag = check_frame(_bundle([*_without_cap(), _cap({2040: 0.2}), relative]), specs)

    assert "frame-missing" in _codes(missing)
    assert "frame-mismatch" in _codes(null)
    assert not same.failed
    assert "frame-mismatch" in _codes(other)
    # A per-year leaf agrees but never stands in for the whole mapping.
    assert "frame-missing" in _codes(leaf)
    assert "frame-mismatch" not in _codes(leaf)
    assert "frame-mismatch" in _codes(wrong_leaf)
    assert not flag.failed


def _price(value: Any, key: str = "costs.emission_prices.co2") -> dict:
    return _frame(key, value, "carbon_price")


ENABLE = _price(value=True, key="costs.emission_prices.enable")
PRICED: dict[str, Any] = {**SPECS, "carbon_price": {2040: 100}}


def test_a_settled_price_sets_enable_and_co2_in_the_common_changes() -> None:
    both = check_frame(_bundle([*FRAME, ENABLE, _price({2040: 100})]), PRICED)
    strings = check_frame(_bundle([*FRAME, ENABLE, _price({"2040": 100.0})]), PRICED)
    scalar = check_frame(_bundle([*FRAME, ENABLE, _price(100)]), PRICED)
    no_enable = check_frame(_bundle([*FRAME, _price({2040: 100})]), PRICED)
    no_co2 = check_frame(_bundle([*FRAME, ENABLE]), PRICED)
    neither = check_frame(_bundle(FRAME), PRICED)

    assert not both.failed
    assert _codes(both, "pass").count("frame-ok") == 8
    assert not strings.failed
    assert not scalar.failed
    for verdict, key in (
        (no_enable, "costs.emission_prices.enable"),
        (no_co2, "costs.emission_prices.co2"),
    ):
        fails = [f for f in verdict.findings if f.code == "frame-missing"]
        assert [f for f in fails if key in f.msg]
    assert len([f for f in neither.findings if f.code == "frame-missing"]) == 2


def test_a_settled_price_must_match_the_bundles_mapping() -> None:
    other = check_frame(_bundle([*FRAME, ENABLE, _price({2040: 50})]), PRICED)
    off = check_frame(
        _bundle([*FRAME, _price(value=False, key="costs.emission_prices.enable")]),
        PRICED,
    )
    leaf = check_frame(
        _bundle([*FRAME, ENABLE, _price(100, "costs.emission_prices.co2.2040")]),
        PRICED,
    )
    wrong_leaf = check_frame(
        _bundle([*FRAME, ENABLE, _price(100, "costs.emission_prices.co2.2050")]),
        PRICED,
    )
    two_years = check_frame(
        _bundle([*FRAME, ENABLE, _price(100)]),
        {**SPECS, "carbon_price": {2040: 100, 2050: 100}},
    )
    dynamic = _price(value=False, key="costs.emission_prices.dynamic")
    flag = check_frame(_bundle([*FRAME, ENABLE, _price({2040: 100}), dynamic]), PRICED)

    assert "frame-mismatch" in _codes(other)
    assert "frame-mismatch" in _codes(off)
    # A per-year leaf agrees but never stands in for the whole mapping.
    assert "frame-mismatch" not in _codes(leaf)
    assert "frame-missing" in _codes(leaf)
    assert "frame-mismatch" in _codes(wrong_leaf)
    assert "frame-mismatch" in _codes(two_years)
    assert not flag.failed


def test_a_null_price_needs_no_change_and_forbids_one() -> None:
    specs = {**SPECS, "carbon_price": None}

    without = check_frame(_bundle(FRAME), specs)
    enabled = check_frame(_bundle([*FRAME, ENABLE]), specs)
    priced = check_frame(_bundle([*FRAME, _price({2040: 100})]), specs)

    assert not without.failed
    for verdict in (enabled, priced):
        fails = [f for f in verdict.findings if f.code == "frame-mismatch"]
        assert len(fails) == 1
        assert "the model default" in fails[0].msg


def test_a_scenario_may_vary_the_price() -> None:
    scenarios = [
        {"name": "reference", "changes": []},
        {"name": "high-price", "changes": [_price({2040: 200})]},
    ]
    specs = {
        **PRICED,
        "scenarios": [
            {"name": "reference", "varies": "reference case"},
            {"name": "high-price", "varies": "a doubled CO2 price"},
        ],
    }

    verdict = check_frame(
        _bundle([*FRAME, ENABLE, _price({2040: 100})], scenarios=scenarios), specs
    )

    assert not verdict.failed
    assert any("varies in this scenario" in f.msg for f in verdict.findings)


def test_a_price_cited_to_a_card_fails() -> None:
    changes = [
        *FRAME,
        ENABLE,
        _change(
            "costs.emission_prices.co2", {2040: 100}, "generation_conversion", "wind"
        ),
    ]

    verdict = check_frame(_bundle(changes), PRICED)

    fails = [f for f in verdict.findings if f.code == "frame-not-specs"]
    assert len(fails) == 1
    assert "card: carbon_price" in fails[0].msg


def test_frame_mismatch_names_both_values() -> None:
    changes = [
        c
        if c["payload"]["key"] != "clustering.cluster_network.n_clusters"
        else _frame("clustering.cluster_network.n_clusters", 10, "spatial_resolution")
        for c in FRAME
    ]

    verdict = check_frame(_bundle(changes), SPECS)

    fails = [f for f in verdict.findings if f.code == "frame-mismatch"]
    assert len(fails) == 1
    assert "is 10 but the specs settles spatial_resolution = 5" in fails[0].msg


def test_countries_must_equal_the_settled_set() -> None:
    changes = [
        c
        if c["payload"]["key"] != "countries"
        else _frame("countries", ["DE", "AT", "FR"], "countries")
        for c in FRAME
    ]

    verdict = check_frame(_bundle(changes), SPECS)

    assert "frame-mismatch" in _codes(verdict)


def test_all_countries_needs_no_change_and_forbids_one() -> None:
    specs = {**SPECS, "countries": "all"}
    without = [c for c in FRAME if c["payload"]["key"] != "countries"]

    assert not check_frame(_bundle(without), specs).failed

    verdict = check_frame(_bundle(FRAME), specs)

    fails = [f for f in verdict.findings if f.code == "frame-mismatch"]
    assert len(fails) == 1
    assert "model default" in fails[0].msg


def _toggles(**flags: bool) -> list[dict]:
    return [_frame(f"sector.{name}", on, "sectors") for name, on in flags.items()]


BASELINE_TOGGLES = ("transport", "heating", "industry", "agriculture")


def test_electricity_only_needs_sector_enabled_and_the_baseline_toggles_off() -> None:
    """pypsa-eur builds the 1990 CO2 baseline from four sector toggles, not
    from sector.enabled, so a power-only study has to switch those off too
    or its cap is a fraction of economy-wide emissions."""
    specs = {**SPECS, "sectors": ["electricity"]}
    all_off = dict.fromkeys(BASELINE_TOGGLES, False)

    missing = check_frame(_bundle(FRAME), specs)
    enabled_only = check_frame(_bundle([*FRAME, *_toggles(enabled=False)]), specs)
    off = check_frame(_bundle([*FRAME, *_toggles(enabled=False, **all_off)]), specs)
    on = check_frame(_bundle([*FRAME, *_toggles(enabled=True, **all_off)]), specs)

    missing_msgs = [f.msg for f in missing.findings if f.code == "frame-missing"]
    for key in ("sector.enabled", *(f"sector.{t}" for t in BASELINE_TOGGLES)):
        assert [m for m in missing_msgs if key in m], key
    assert "frame-missing" in _codes(enabled_only)
    assert not off.failed
    assert "frame-mismatch" in _codes(on)


def test_a_sector_subset_sets_every_toggle() -> None:
    specs = {**SPECS, "sectors": ["heating"]}
    toggles = _toggles(
        enabled=True,
        transport=False,
        heating=True,
        biomass=False,
        industry=False,
        shipping=False,
        aviation=False,
        agriculture=False,
        fossil_fuels=False,
    )

    full = check_frame(_bundle([*FRAME, *toggles]), specs)
    partial = check_frame(_bundle([*FRAME, *toggles[:-1]]), specs)
    wrong = check_frame(
        _bundle([*FRAME, *toggles[:1], *_toggles(transport=True), *toggles[2:]]),
        specs,
    )

    assert not full.failed
    assert _codes(full, "pass").count("frame-ok") == 6 + len(toggles)
    fails = [f for f in partial.findings if f.code == "frame-missing"]
    assert len(fails) == 1
    assert "sector.fossil_fuels" in fails[0].msg
    assert "frame-mismatch" in _codes(wrong)


def test_all_sectors_needs_no_toggle_and_forbids_one() -> None:
    assert not check_frame(_bundle(FRAME), SPECS).failed

    verdict = check_frame(_bundle([*FRAME, *_toggles(heating=False)]), SPECS)

    fails = [f for f in verdict.findings if f.code == "frame-mismatch"]
    assert len(fails) == 1
    assert "model default" in fails[0].msg


def test_a_changed_assumption_is_a_costs_change_citing_the_specs() -> None:
    specs = {**SPECS, "assumptions": ["onwind investment 1200 EUR/kW (2040)"]}
    change = _frame("costs.overwrites", {"investment": {"onwind": 1200}}, "assumptions")

    accepted_defaults = check_frame(_bundle(FRAME), specs)
    changed = check_frame(_bundle([*FRAME, change]), specs)
    misfiled = check_frame(
        _bundle(
            [*FRAME, _frame("renewable.onwind.capacity_per_sqkm", 4.0, "assumptions")]
        ),
        specs,
    )

    assert not accepted_defaults.failed  # accepted defaults need no change
    assert not changed.failed
    assert "frame-key-mismatch" in _codes(misfiled)


def test_hourly_means_averaging_false() -> None:
    specs = {**SPECS, "temporal_resolution": "hourly"}
    ok = [
        c
        if c["payload"]["key"] != "clustering.temporal.averaging"
        else _frame("clustering.temporal.averaging", False, "temporal_resolution")  # noqa: FBT003
        for c in FRAME
    ]

    assert not check_frame(_bundle(ok), specs).failed
    assert "frame-mismatch" in _codes(check_frame(_bundle(FRAME), specs))


def test_a_scalar_horizon_agrees_with_a_one_element_list() -> None:
    changes = [
        c
        if c["payload"]["key"] != "planning_horizons"
        else _frame("planning_horizons", 2040, "planning_horizons")
        for c in FRAME
    ]

    assert not check_frame(_bundle(changes), SPECS).failed


def test_a_frame_key_cited_to_a_card_fails() -> None:
    changes = [
        c
        if c["payload"]["key"] != "countries"
        else _change("countries", ["DE"], "generation_conversion", "wind")
        for c in FRAME
    ]

    verdict = check_frame(_bundle(changes), SPECS)

    fails = [f for f in verdict.findings if f.code == "frame-not-specs"]
    assert len(fails) == 1
    assert "card: countries" in fails[0].msg


def test_a_specs_citation_must_govern_the_key() -> None:
    changes = [
        *FRAME,
        _frame("renewable.onwind.capacity_per_sqkm", 4.0, "spatial_resolution"),
    ]

    verdict = check_frame(_bundle(changes), SPECS)

    assert "frame-key-mismatch" in _codes(verdict)


def test_an_unknown_specs_key_is_a_frame_key_mismatch() -> None:
    changes = [*FRAME, _frame("renewable.onwind.capacity_per_sqkm", 4.0, "question")]

    verdict = check_frame(_bundle(changes), SPECS)

    assert "frame-key-mismatch" in _codes(verdict)


def test_an_unsettled_specs_key_fails() -> None:
    specs = {k: v for k, v in SPECS.items() if k != "spatial_resolution"}

    verdict = check_frame(_bundle(FRAME), specs)

    assert "specs-key-unsettled" in _codes(verdict)


def test_scenario_changes_may_vary_a_frame_value() -> None:
    scenarios = [
        {"name": "reference", "changes": []},
        {
            "name": "coarse",
            "changes": [
                _frame("clustering.cluster_network.n_clusters", 2, "spatial_resolution")
            ],
        },
    ]
    specs = {
        **SPECS,
        "scenarios": [
            {"name": "reference", "varies": "reference case"},
            {"name": "coarse", "varies": "coarse case"},
        ],
    }

    verdict = check_frame(_bundle(FRAME, scenarios=scenarios), specs)

    assert not verdict.failed
    assert any("varies in this scenario" in f.msg for f in verdict.findings)


def test_scenario_changes_still_need_a_governing_citation() -> None:
    scenarios = [
        {"name": "a", "changes": [_change("countries", ["FR"], "demand", "load")]},
    ]
    specs = {**SPECS, "scenarios": [{"name": "a", "varies": "a case"}]}

    verdict = check_frame(_bundle(FRAME, scenarios=scenarios), specs)

    assert "frame-not-specs" in _codes(verdict)


def test_scenarios_must_match_the_specs_in_order() -> None:
    scenarios = [{"name": "a", "changes": []}, {"name": "b", "changes": []}]

    reversed_order = check_frame(
        _bundle(FRAME, scenarios=scenarios),
        {
            **SPECS,
            "scenarios": [
                {"name": "b", "varies": "b case"},
                {"name": "a", "varies": "a case"},
            ],
        },
    )
    undeclared = check_frame(_bundle(FRAME, scenarios=scenarios), SPECS)
    matching = check_frame(
        _bundle(FRAME, scenarios=scenarios),
        {
            **SPECS,
            "scenarios": [
                {"name": "a", "varies": "a case"},
                {"name": "b", "varies": "b case"},
            ],
        },
    )

    assert "scenarios-mismatch" in _codes(reversed_order)
    assert "scenarios-mismatch" in _codes(undeclared)
    assert "scenarios-ok" in _codes(matching, "pass")


def test_methods_must_match_the_specs() -> None:
    undeclared = check_frame(_bundle(FRAME, methods=["pathway"]), SPECS)
    matching = check_frame(
        _bundle(FRAME, methods=["pathway"]), {**SPECS, "methods": ["pathway"]}
    )

    assert "methods-mismatch" in _codes(undeclared)
    assert "methods-ok" in _codes(matching, "pass")


def test_governing_spec_covers_prefixes_and_exact_keys() -> None:
    assert governing_spec("co2_budget.upper.2040").specs_key == "emissions_target"
    assert governing_spec("costs.emission_prices.co2").specs_key == "carbon_price"
    assert governing_spec("countries").specs_key == "countries"
    assert governing_spec("sector.heating").specs_key == "sectors"
    assert governing_spec("costs.overwrites").specs_key == "assumptions"
    assert governing_spec("costs.year") is None
    assert governing_spec("sector.district_heating.potential") is None
    assert governing_spec("renewable.onwind.capacity_per_sqkm") is None


def test_a_note_is_intent_and_never_governs_a_change() -> None:
    changes = [*FRAME, _frame("renewable.onwind.capacity_per_sqkm", 4.0, "notes")]

    verdict = check_frame(
        _bundle(changes), {**SPECS, "notes": ["keep the wind density default"]}
    )

    assert "frame-key-mismatch" in _codes(verdict)
