"""check_config_semantics: are a bundle's `adjustments.*` and `costs.*`
changes in the shapes pypsa-eur actually reads?

Pure over the change list and a default config, no model checkout: the
rules encode scripts/prepare_network.py:modify_attribute's nesting and
scripts/process_cost_data.py's overwrite loop, which the config schema does
not express (it admits any three-deep mapping under adjustments and types
overwrite values only).
"""

from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.referee.bundle import (
    ConfigChange,
    ConfigPayload,
    Justification,
)
from pypsa_app.backend.referee.config_semantics import (
    check_config_semantics,
    flatten_leaves,
)
from pypsa_app.backend.referee.verdict import Verdict

DEFAULT_CFG: dict[str, Any] = {
    "electricity": {
        "renewable_carriers": ["onwind", "solar", "solar-hsat"],
        "conventional_carriers": ["CCGT", "nuclear"],
        "extendable_carriers": {"Generator": ["onwind", "solar", "CCGT"]},
    },
    "adjustments": {"electricity": False, "sector": False},
    "costs": {"overwrites": {}, "capital_cost": {}, "marginal_cost": {}},
}


def _change(key: str, value: Any) -> tuple[str, ConfigChange]:
    return (
        "1/0",
        ConfigChange(
            kind="config",
            payload=ConfigPayload(key=key, value=value),
            justified_by=Justification(
                book="generation_conversion",  # type: ignore[arg-type]
                card="wind",
                rung="L1",  # type: ignore[arg-type]
            ),
        ),
    )


def _check(
    *changes: tuple[str, ConfigChange],
    model: str = "pypsa-eur",
    model_root: Path | None = None,
) -> Verdict:
    return check_config_semantics(
        model,
        list(changes),
        DEFAULT_CFG,  # type: ignore[arg-type]
        model_root=model_root,
    )


EUR_ROOT = Path(__file__).parent.parent / "workflows" / "pypsa-eur"

# A cut of the fork's plotting.default.yaml: the carriers of several
# components, none of them a generator of DEFAULT_CFG's lists.
PLOTTING_YAML = """\
plotting:
  nice_names:
    H2 Electrolysis: H2 electrolysis
    geothermal heat: Geothermal heat
  tech_colors:
    geothermal: '#ba91b1'
    geothermal heat: '#ba91b1'
    urban central geothermal heat pump: '#4f2144'
    H2 Electrolysis: '#ff29d9'
    battery: '#ace37f'
"""


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    (root / "config").mkdir(parents=True)
    (root / "config" / "plotting.default.yaml").write_text(PLOTTING_YAML)
    return root


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def _msgs(verdict: Verdict, code: str) -> list[str]:
    return [f.msg for f in verdict.findings if f.code == code]


# --- flatten_leaves ---------------------------------------------------------


def test_flatten_leaves_extends_the_key_by_every_mapping_level() -> None:
    leaves = flatten_leaves(
        "adjustments.electricity.factor",
        {"Generator": {"solar": {"capital_cost": 1.1}, "onwind": {"p_nom_max": 0.5}}},
    )

    assert leaves == [
        ("adjustments.electricity.factor.Generator.solar.capital_cost", 1.1),
        ("adjustments.electricity.factor.Generator.onwind.p_nom_max", 0.5),
    ]


def test_flatten_leaves_stops_at_a_year_mapping_and_at_scalars() -> None:
    assert flatten_leaves("a.b", {2030: 1.1, 2040: 1.2}) == [
        ("a.b", {2030: 1.1, 2040: 1.2})
    ]
    assert flatten_leaves("a.b", {"2030": 1.1}) == [("a.b", {"2030": 1.1})]
    assert flatten_leaves("a.b", 3) == [("a.b", 3)]
    assert flatten_leaves("a.b", {}) == [("a.b", {})]
    assert flatten_leaves("a.b", [1, 2]) == [("a.b", [1, 2])]


# --- adjustments ------------------------------------------------------------


def test_a_well_formed_factor_passes_as_a_leaf_key_and_as_a_mapping() -> None:
    leaf = _check(
        _change("adjustments.electricity.factor.Generator.solar.capital_cost", 1.1)
    )
    mapping = _check(
        _change(
            "adjustments.electricity.factor",
            {"Generator": {"solar": {"capital_cost": 1.1}}},
        )
    )

    assert not leaf.failed
    assert not mapping.failed
    assert _codes(leaf, "pass") == ["adjustment-shape"]
    assert _codes(mapping, "pass") == ["adjustment-shape"]
    assert _codes(leaf, "warn") == []


def test_carrier_and_attribute_swapped_fails_and_names_the_shape() -> None:
    """The Spain study's iteration 3, verbatim: pypsa-eur's modify_attribute
    finds no generator with carrier `capital_cost` and skips it silently."""
    verdict = _check(
        _change(
            "adjustments.electricity.factor",
            {"Generator": {"capital_cost": {"solar": 1.1, "solar-hsat": 1.1}}},
        )
    )

    assert _codes(verdict, "fail") == ["adjustment-shape", "adjustment-shape"]
    msg = _msgs(verdict, "adjustment-shape")[0]
    assert "swapped" in msg
    assert "adjustments.electricity.factor.Generator.solar.capital_cost" in msg
    assert "<Component>.<carrier>.<attribute>" in msg


def test_an_unknown_component_or_attribute_fails() -> None:
    component = _check(
        _change("adjustments.electricity.factor.Generators.solar.capital_cost", 1.1)
    )
    attribute = _check(
        _change("adjustments.electricity.factor.Generator.solar.cost", 1.1)
    )

    assert _codes(component, "fail") == ["adjustment-shape"]
    assert "not a PyPSA component" in _msgs(component, "adjustment-shape")[0]
    assert _codes(attribute, "fail") == ["adjustment-shape"]
    assert (
        "not a static attribute of Generator" in _msgs(attribute, "adjustment-shape")[0]
    )


def test_a_leaf_of_the_wrong_depth_fails() -> None:
    short = _check(_change("adjustments.electricity.factor.Generator.solar", 1.1))
    long = _check(
        _change(
            "adjustments.electricity.factor.Generator.solar.capital_cost.extra", 1.1
        )
    )
    stub = _check(_change("adjustments.electricity.factor", {"Generator": 1.1}))

    assert _codes(short, "fail") == ["adjustment-shape"]
    assert "2 segment(s)" in _msgs(short, "adjustment-shape")[0]
    assert _codes(long, "fail") == ["adjustment-shape"]
    assert _codes(stub, "fail") == ["adjustment-shape"]


def test_a_whole_block_bool_is_not_a_shape_error() -> None:
    off = _check(_change("adjustments.electricity", value=False))
    mode_off = _check(_change("adjustments.sector.factor", value=False))
    empty = _check(_change("adjustments.electricity.factor", {}))

    assert not off.failed
    assert not mode_off.failed
    assert not empty.failed


def test_a_factor_must_be_a_number_or_a_year_mapping() -> None:
    string = _check(
        _change("adjustments.electricity.factor.Generator.solar.capital_cost", "+10%")
    )
    years = _check(
        _change(
            "adjustments.electricity.factor.Generator.solar.capital_cost",
            {2030: 1.1, 2040: 1.2},
        )
    )
    boolean = _check(
        _change(
            "adjustments.electricity.absolute.Generator.solar.p_nom_max", value=True
        )
    )

    assert _codes(string, "fail") == ["adjustment-value"]
    assert not years.failed
    assert _codes(boolean, "fail") == ["adjustment-value"]


def test_a_generator_carrier_outside_the_config_lists_warns() -> None:
    unknown = _check(
        _change("adjustments.electricity.factor.Generator.solr.capital_cost", 1.1)
    )
    hydro = _check(
        _change("adjustments.electricity.factor.StorageUnit.PHS.capital_cost", 1.1)
    )
    link = _check(
        _change("adjustments.sector.factor.Link.H2 Electrolysis.capital_cost", 1.1)
    )

    assert _codes(unknown, "warn") == ["adjustment-carrier"]
    assert not unknown.failed
    assert _codes(hydro, "warn") == []
    assert _codes(link, "warn") == []


def test_a_bundle_change_to_the_carrier_lists_widens_the_known_set() -> None:
    added = _check(
        _change(
            "electricity.extendable_carriers", {"Generator": ["onwind", "geothermal"]}
        ),
        _change(
            "adjustments.electricity.factor.Generator.geothermal.capital_cost", 1.1
        ),
    )

    assert _codes(added, "warn") == []


def test_with_a_checkout_a_carrier_of_any_component_passes(checkout: Path) -> None:
    link = _check(
        _change("adjustments.sector.factor.Link.H2 Electrolysis.capital_cost", 1.1),
        model_root=checkout,
    )
    store = _check(
        _change("adjustments.sector.factor.Store.battery.capital_cost", 0.9),
        model_root=checkout,
    )
    # The config's generator lists stay known beside the plotting carriers.
    generator = _check(
        _change("adjustments.electricity.factor.Generator.CCGT.marginal_cost", 1.2),
        model_root=checkout,
    )

    for verdict in (link, store, generator):
        assert not verdict.failed
        assert _codes(verdict, "warn") == []
        assert "adjustment-carrier" in _codes(verdict, "pass")


def test_with_a_checkout_a_carrier_no_component_carries_fails_naming_the_nearest(
    checkout: Path,
) -> None:
    """The 2026-10-30 bundle: the EGS wells carry `geothermal heat`, and
    `enhanced geothermal` is only part of their names."""
    verdict = _check(
        _change("adjustments.sector.factor.Link.enhanced geothermal.capital_cost", 0.5),
        model_root=checkout,
    )

    assert _codes(verdict, "fail") == ["adjustment-carrier"]
    [msg] = _msgs(verdict, "adjustment-carrier")
    assert msg.startswith(
        "1/0: no component of the pinned fork carries 'enhanced geothermal'; "
        "the nearest known carriers are "
    )
    assert "'geothermal heat'" in msg
    assert "'battery'" not in msg


def test_with_a_checkout_a_generator_outside_the_lists_fails_too(
    checkout: Path,
) -> None:
    verdict = _check(
        _change("adjustments.electricity.factor.Generator.solr.capital_cost", 1.1),
        model_root=checkout,
    )

    assert _codes(verdict, "fail") == ["adjustment-carrier"]
    assert "'solar'" in _msgs(verdict, "adjustment-carrier")[0]


def test_without_a_checkout_only_a_generator_warns(tmp_path: Path) -> None:
    """No checkout, or one without the plotting config, keeps the old
    behaviour: a generator outside the config lists warns, every other
    component is unchecked."""
    link = _check(
        _change("adjustments.sector.factor.Link.enhanced geothermal.capital_cost", 0.5)
    )
    generator = _check(
        _change("adjustments.electricity.factor.Generator.solr.capital_cost", 1.1),
        model_root=tmp_path,
    )

    assert not link.failed
    assert _codes(link, "warn") == []
    assert not generator.failed
    assert _codes(generator, "warn") == ["adjustment-carrier"]


@pytest.mark.skipif(
    not (EUR_ROOT / "config" / "plotting.default.yaml").is_file(),
    reason="pypsa-eur submodule not checked out",
)
def test_the_real_fork_names_geothermal_heat_for_enhanced_geothermal() -> None:
    wrong = _check(
        _change("adjustments.sector.factor.Link.enhanced geothermal.capital_cost", 0.5),
        model_root=EUR_ROOT,
    )
    right = _check(
        _change("adjustments.sector.factor.Link.geothermal heat.capital_cost", 0.5),
        _change(
            "adjustments.sector.factor.Link.geothermal industry heat.capital_cost",
            0.5,
        ),
        model_root=EUR_ROOT,
    )

    assert _codes(wrong, "fail") == ["adjustment-carrier"]
    assert "'geothermal heat'" in _msgs(wrong, "adjustment-carrier")[0]
    assert not right.failed
    assert _codes(right, "warn") == []


def test_without_a_default_config_the_carrier_warn_is_silent() -> None:
    verdict = check_config_semantics(
        "pypsa-eur",
        [
            _change(
                "adjustments.electricity.factor.Generator.anything.capital_cost", 1.1
            )
        ],
        None,
    )

    assert _codes(verdict, "warn") == []
    assert not verdict.failed


# --- cost overwrites --------------------------------------------------------


def test_a_raw_overwrite_with_a_number_passes() -> None:
    verdict = _check(_change("costs.overwrites.investment.onwind", 1200.0))

    assert not verdict.failed
    assert _codes(verdict, "pass") == ["cost-overwrite"]


def test_a_relative_string_under_overwrites_fails_and_points_at_adjustments() -> None:
    """The Spain study's iteration 2, verbatim."""
    verdict = _check(
        _change("costs.overwrites.investment", {"solar-utility": "+10%"}),
    )

    assert _codes(verdict, "fail") == ["cost-overwrite-value"]
    assert "adjustments." in _msgs(verdict, "cost-overwrite-value")[0]


def test_prepared_attributes_under_overwrites_are_clobbered() -> None:
    verdict = _check(_change("costs.overwrites.capital_cost.onwind", 90000.0))

    assert _codes(verdict, "fail") == ["cost-overwrite-clobbered"]
    assert "costs.capital_cost.onwind" in _msgs(verdict, "cost-overwrite-clobbered")[0]


def test_an_unknown_overwrite_parameter_fails() -> None:
    verdict = _check(_change("costs.overwrites.cost.onwind", 1.0))

    assert _codes(verdict, "fail") == ["cost-overwrite-param"]


def test_overwrite_depth_is_parameter_then_technology() -> None:
    shallow = _check(_change("costs.overwrites.investment", 1200.0))
    deep = _check(_change("costs.overwrites.investment.onwind.2030", 1200.0))
    empty = _check(_change("costs.overwrites", {}))

    assert _codes(shallow, "fail") == ["cost-overwrite-shape"]
    assert _codes(deep, "fail") == ["cost-overwrite-shape"]
    assert not empty.failed


def test_a_raw_solar_overwrite_warns_about_the_solar_utility_alias() -> None:
    verdict = _check(_change("costs.overwrites.investment.solar", 500.0))

    assert not verdict.failed
    assert _codes(verdict, "warn") == ["cost-overwrite-alias"]
    assert "solar-utility" in _msgs(verdict, "cost-overwrite-alias")[0]


def test_prepared_cost_keys_take_numbers_only() -> None:
    good = _check(_change("costs.capital_cost.onwind", 90000.0))
    bad = _check(_change("costs.marginal_cost", {"CCGT": "high"}))

    assert _codes(good, "pass") == ["cost-overwrite"]
    assert _codes(bad, "fail") == ["cost-overwrite-value"]


# --- scope ------------------------------------------------------------------


def test_other_keys_and_other_models_are_left_alone() -> None:
    other_key = _check(_change("renewable.onwind.capacity_per_sqkm", 4.0))
    earth = _check(
        _change(
            "adjustments.electricity.factor",
            {"Generator": {"capital_cost": {"solar": 1}}},
        ),
        model="pypsa-earth",
    )

    assert other_key.findings == []
    assert _codes(earth, "skip") == ["semantics-skip"]
    assert not earth.failed
