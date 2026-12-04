"""check_specs, entry_error and specs_block: the study row's typed framing keys."""

import re
from typing import Any

import pytest
import yaml

from pypsa_app.backend.schemas.study import Stage, Verdict
from pypsa_app.backend.services.study.specs import (
    KEYS,
    POWER_ONLY,
    check_profile_keys,
    check_specs,
    entry_error,
    key_for_profile,
    required_keys,
    specs_block,
)
from pypsa_app.backend.workflows.profile import SpecsRules, get_profile

EUR = get_profile("pypsa-eur")

GOOD_SPECS = """
keys:
  question:
    value: "What is the cheapest way to decarbonize heat in DE by 2040?"
    why: "the user's framing, kept verbatim"
  model:
    value: pypsa-eur
    why: "geography is Germany, in scope for eur"
  countries:
    value: [DE]
    why: "the user narrowed the study to Germany"
  topic_card:
    value: heat-decarbonisation
    why: "the one topic card the study runs on"
  sectors:
    value: all
    why: "the model's default coupling, kept"
  carriers:
    value: [air-source-heat-pump]
    why: "the technology the question hinges on"
  foresight:
    value: overnight
    why: "single-year is the default, no pathway cited"
  planning_horizons:
    value: [2040]
    why: "single target year, matches overnight foresight"
  spatial_resolution:
    value: 5
    why: "five nodes keep the solve laptop-sized"
  temporal_resolution:
    value: 168h
    why: "weekly averaging, the question is not about time"
  emissions_target:
    value: null
    why: "the user wants an uncapped run"
  carbon_price:
    value: null
    why: "no explicit price, the cap alone constrains CO2"
  extraction:
    value: "system cost"
    why: "the number that answers the question"
  scenarios:
    value: null
    why: "one case: the question asks for a level, not a comparison"
  policy:
    value: "the 2040 heat decarbonisation target, no subsidy in scope"
    why: "the user named the target; subsidies are out of scope"
"""


def _specs(text: str) -> dict[str, Any]:
    doc = yaml.safe_load(text) or {}
    keys: dict[str, Any] = doc.get("keys") or {}
    return keys


def _check(text: str, stage: Stage = "pre-bundle", profile: Any = EUR) -> Verdict:
    return check_specs(_specs(text), stage, profile)


def _fail_codes(verdict: Verdict) -> list[str]:
    return [f.code for f in verdict.findings if f.level == "fail"]


def test_an_empty_mapping_passes_at_scoping() -> None:
    assert check_specs({}, "scoping", EUR).failed is False


def test_good_specs_has_zero_fails_at_pre_bundle() -> None:
    assert _check(GOOD_SPECS).failed is False


def test_fifteen_required_keys_empty_fails_at_pre_bundle_not_scoping() -> None:
    scoping = check_specs({}, "scoping", EUR)
    pre_bundle = check_specs({}, "pre-bundle", EUR)

    assert scoping.failed is False
    assert pre_bundle.failed is True
    assert _fail_codes(pre_bundle).count("key-missing") == 15


@pytest.mark.parametrize(
    "good", ["value: [electricity]", "value: [heating, transport]", "value: all"]
)
def test_sectors_are_all_electricity_or_the_coupled_sectors(good: str) -> None:
    assert _check(GOOD_SPECS.replace("value: all", good)).failed is False


@pytest.mark.parametrize("bad", ["value: [heat]", "value: electricity", "value: []"])
def test_sectors_outside_the_vocabulary_fail(bad: str) -> None:
    codes = _fail_codes(_check(GOOD_SPECS.replace("value: all", bad)))

    assert "key-shape" in codes or "value-empty" in codes


def test_countries_all_is_the_model_default() -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: all").replace(
        "value: 5\n", "value: 40\n"
    )

    assert _check(text).failed is False


@pytest.mark.parametrize(
    "bad", ["value: [de]", "value: [DEU]", "value: europe", "value: []"]
)
def test_countries_are_upper_case_iso2_codes_or_all(bad: str) -> None:
    codes = _fail_codes(_check(GOOD_SPECS.replace("value: [DE]", bad)))

    assert "key-shape" in codes or "value-empty" in codes


def test_fewer_nodes_than_countries_fails() -> None:
    verdict = _check(
        GOOD_SPECS.replace("value: [DE]", "value: [DE, AT, FR, PL, NL, BE]")
    )

    assert "nodes-below-countries" in _fail_codes(verdict)
    assert any("6 countries" in f.msg for f in verdict.findings)


def test_all_countries_on_pypsa_eur_needs_forty_nodes() -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: all")

    too_few = _check(text)
    enough = _check(text.replace("value: 5\n", "value: 40\n"))

    assert "nodes-below-countries" in _fail_codes(too_few)
    assert "nodes-below-countries" not in _fail_codes(enough)


POLICY_VALUE = 'value: "the 2040 heat decarbonisation target, no subsidy in scope"'
CARRIERS_VALUE = "value: [air-source-heat-pump]"


@pytest.mark.parametrize(
    "good", ["value: [onshore-wind, battery-storage]", "value: null"]
)
def test_carriers_are_card_ids_or_an_explicit_none_in_particular(good: str) -> None:
    assert _check(GOOD_SPECS.replace(CARRIERS_VALUE, good)).failed is False


@pytest.mark.parametrize("bad", ["value: onshore-wind", 'value: [""]', "value: 3"])
def test_carriers_shapes_that_are_not_a_list_fail(bad: str) -> None:
    assert "key-shape" in _fail_codes(_check(GOOD_SPECS.replace(CARRIERS_VALUE, bad)))


def test_an_empty_carriers_list_is_not_a_settled_key() -> None:
    """None in particular is null with a why, [] is an unsettled entry."""
    verdict = _check(GOOD_SPECS.replace(CARRIERS_VALUE, "value: []"))

    assert "value-empty" in _fail_codes(verdict)


def test_carriers_is_due_at_pre_bundle_not_scoping() -> None:
    without = GOOD_SPECS.replace(
        "  carriers:\n    " + CARRIERS_VALUE + "\n"
        '    why: "the technology the question hinges on"\n',
        "",
    )
    assert "carriers" not in without

    assert _check(without, "scoping").failed is False
    assert _check(without).failed is True


@pytest.mark.parametrize("good", ['value: "the coal phase-out by 2038"', "value: null"])
def test_policy_is_the_users_words_or_an_explicit_null(good: str) -> None:
    assert _check(GOOD_SPECS.replace(POLICY_VALUE, good)).failed is False


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ("value: [coal phase-out]", "key-shape"),
        ("value: 2038", "key-shape"),
        ('value: ""', "value-empty"),
    ],
)
def test_policy_shapes_that_are_not_a_sentence_fail(bad: str, code: str) -> None:
    assert code in _fail_codes(_check(GOOD_SPECS.replace(POLICY_VALUE, bad)))


def test_policy_is_due_at_pre_bundle_not_scoping() -> None:
    without = GOOD_SPECS.replace(
        "  policy:\n    " + POLICY_VALUE + "\n"
        '    why: "the user named the target; subsidies are out of scope"\n',
        "",
    )
    assert "policy" not in without

    assert _check(without, "scoping").failed is False
    assert "key-missing" in _fail_codes(_check(without))


UNCAPPED = 'value: null\n    why: "the user wants an uncapped run"'
SCENARIOS_NULL = (
    'value: null\n    why: "one case: the question asks for a level, not a comparison"'
)


@pytest.mark.parametrize(
    "good",
    [
        "value: {2040: 0.2}",
        "value: {2030: 0.45, 2050: 0}",
        'value: {"2040": 0.2}',
        "value: null",
    ],
)
def test_emissions_target_is_a_year_to_fraction_mapping_or_null(good: str) -> None:
    text = GOOD_SPECS.replace(UNCAPPED, good + '\n    why: "the agreed cap"')

    assert _check(text).failed is False


@pytest.mark.parametrize(
    "bad",
    [
        'value: "80% below 1990 by 2040"',
        "value: {2040: 2}",
        'value: {"20x0": 0.2}',
        'value: {"²": 0.2}',
        "value: {1850: 0.2}",
        "value: {}",
    ],
)
def test_emissions_target_shapes_that_no_cap_can_express_fail(bad: str) -> None:
    codes = _fail_codes(
        _check(GOOD_SPECS.replace(UNCAPPED, bad + '\n    why: "the agreed cap"'))
    )

    assert "key-shape" in codes or "value-empty" in codes


NO_PRICE = 'value: null\n    why: "no explicit price, the cap alone constrains CO2"'


@pytest.mark.parametrize(
    "good", ["value: 0", "value: 85", "value: 85.5", "value: null"]
)
def test_carbon_price_is_a_non_negative_number_or_null(good: str) -> None:
    text = GOOD_SPECS.replace(NO_PRICE, good + '\n    why: "the agreed price"')

    assert _check(text).failed is False


@pytest.mark.parametrize(
    "bad",
    ['value: "85 EUR/t"', "value: -10", "value: true", "value: .nan", "value: .inf"],
)
def test_carbon_price_shapes_that_are_not_a_price_fail(bad: str) -> None:
    text = GOOD_SPECS.replace(NO_PRICE, bad + '\n    why: "the agreed price"')

    assert "key-shape" in _fail_codes(_check(text))


def test_carbon_price_is_required_only_where_the_profile_lists_it() -> None:
    without = GOOD_SPECS.replace("  carbon_price:\n    " + NO_PRICE + "\n", "")
    assert "carbon_price" not in without

    assert "key-missing" in _fail_codes(_check(without))
    assert _check(without, profile=None).failed is False


def test_wrong_enum_value_for_foresight_fails() -> None:
    verdict = _check(GOOD_SPECS.replace("value: overnight", "value: bogus"))

    assert verdict.failed is True
    assert "key-shape" in _fail_codes(verdict)


def test_why_at_25_words_fails() -> None:
    long_why = " ".join(f"word{i}" for i in range(25))
    text = GOOD_SPECS.replace(
        'why: "the user\'s framing, kept verbatim"', f'why: "{long_why}"'
    )

    verdict = _check(text)

    assert verdict.failed is True
    assert "why-too-long" in _fail_codes(verdict)


def test_spatial_resolution_must_be_an_integer() -> None:
    verdict = _check(GOOD_SPECS.replace("value: 5\n", "value: five\n"))

    assert "key-shape" in _fail_codes(verdict)


def test_temporal_resolution_is_hourly_or_an_offset() -> None:
    good = GOOD_SPECS.replace("value: 168h", "value: hourly")
    bad = GOOD_SPECS.replace("value: 168h", "value: weekly")

    assert "key-shape" not in _fail_codes(_check(good))
    assert "key-shape" in _fail_codes(_check(bad))


@pytest.mark.parametrize(
    "good",
    [
        (
            "value: [{name: reference, varies: as shipped}, "
            "{name: tight-cap, varies: CO2 at 10% of 1990}]\n    why: two"
        ),
        (
            "value:\n      - {name: baseline, varies: no phase-out}\n"
            "      - {name: phase-out, varies: coal off by 2030}\n"
            "      - {name: early, varies: coal off by 2028}\n"
            "    why: an intervention against a baseline"
        ),
    ],
)
def test_scenarios_are_named_cases_with_what_each_varies(good: str) -> None:
    assert _check(GOOD_SPECS.replace(SCENARIOS_NULL, good)).failed is False


@pytest.mark.parametrize(
    "bad",
    [
        "value: [reference, tight-cap]\n    why: names only",
        "value: {reference: as shipped, tight: capped}\n    why: a mapping",
        "value: [{name: Reference Case, varies: a}, {name: t, varies: b}]\n    why: x",
        'value: [{name: reference, varies: a}, {name: tight, varies: ""}]\n    why: x',
        "value: [{name: reference, varies: a}, {name: tight}]\n    why: x",
        "value: [{name: study, varies: the one case}]\n    why: one",
    ],
)
def test_scenarios_that_are_not_a_comparison_list_fail(bad: str) -> None:
    assert "key-shape" in _fail_codes(_check(GOOD_SPECS.replace(SCENARIOS_NULL, bad)))


def test_scenarios_is_due_at_pre_bundle_not_scoping() -> None:
    without = GOOD_SPECS.replace("  scenarios:\n    " + SCENARIOS_NULL + "\n", "")
    assert "scenarios" not in without

    assert _check(without, "scoping").failed is False
    assert "key-missing" in _fail_codes(_check(without))


def test_malformed_country_code_is_named_in_the_message() -> None:
    verdict = _check(GOOD_SPECS.replace("value: [DE]", "value: [DEU]"))

    assert any(f.code == "key-shape" and "'DEU'" in f.msg for f in verdict.findings)


def test_emissions_fraction_above_one_and_a_half_is_refused() -> None:
    text = GOOD_SPECS.replace(UNCAPPED, 'value: {2040: 1.6}\n    why: "cap"')

    assert "key-shape" in _fail_codes(_check(text))


def test_unsettled_cross_key_inputs_do_not_trigger_cross_checks() -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: [DE, AT, FR]").replace(
        "value: 5\n", "value: five\n"
    )

    codes = _fail_codes(_check(text))

    assert "key-shape" in codes
    assert "nodes-below-countries" not in codes


def test_an_unknown_key_fails_key_unknown() -> None:
    specs = {"bogus": {"value": 1, "why": "x"}}

    assert "key-unknown" in _fail_codes(check_specs(specs, "scoping", EUR))


@pytest.mark.parametrize("gone", ["runs", "solved_network"])
def test_the_file_era_keys_are_not_in_the_vocabulary(gone: str) -> None:
    assert gone not in {key.id for key in KEYS}
    assert "key-unknown" in _fail_codes(
        check_specs({gone: {"value": "x", "why": "y"}}, "scoping", EUR)
    )


@pytest.mark.parametrize("entry", ["text", ["a"], {"value": 1, "why": "x", "extra": 1}])
def test_an_entry_that_is_not_value_and_why_fails_specs_shape(entry: Any) -> None:
    verdict = check_specs({"question": entry}, "scoping", EUR)

    assert "specs-shape" in _fail_codes(verdict)


def test_a_missing_why_fails() -> None:
    verdict = check_specs({"question": {"value": "q"}}, "scoping", EUR)

    assert "why-missing" in _fail_codes(verdict)


def test_an_empty_value_fails() -> None:
    verdict = check_specs({"question": {"value": "  ", "why": "w"}}, "scoping", EUR)

    assert "value-empty" in _fail_codes(verdict)


# --- entry_error ----------------------------------------------------------------


def test_entry_error_is_empty_for_a_legal_entry() -> None:
    assert (
        entry_error("question", {"value": "why not", "why": "the user asked"}, EUR)
        == []
    )


@pytest.mark.parametrize(
    ("key", "entry", "code"),
    [
        ("bogus", {"value": 1, "why": "x"}, "key-unknown"),
        ("spatial_resolution", {"value": "five", "why": "x"}, "key-shape"),
        ("question", {"value": "", "why": "x"}, "value-empty"),
        ("question", {"value": "q", "why": ""}, "why-missing"),
        ("question", {"value": "q", "why": "w " * 25}, "why-too-long"),
    ],
)
def test_entry_error_names_the_one_entrys_findings(
    key: str, entry: dict[str, Any], code: str
) -> None:
    findings = entry_error(key, entry, EUR)

    assert [f.code for f in findings] == [code]
    assert all(f.level == "fail" for f in findings)


def test_entry_error_reads_the_profiles_sector_vocabulary() -> None:
    assert entry_error("sectors", {"value": ["heat"], "why": "x"}, EUR) != []
    assert entry_error("sectors", {"value": ["heat"], "why": "x"}, None) == []


# --- horizons against foresight ---------------------------------------------------


def test_overnight_foresight_needs_exactly_one_horizon() -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]")

    assert "horizons-foresight" in _fail_codes(_check(text, "scoping"))


def test_a_pathway_may_settle_several_horizons() -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]").replace(
        "value: overnight", "value: myopic"
    )

    assert "horizons-foresight" not in _fail_codes(_check(text, "scoping"))


# --- notes ------------------------------------------------------------------------

NOTES = (
    "  notes:\n    value: [keep coal online until 2030]\n    why: the user said so\n"
)


@pytest.mark.parametrize("stage", ["scoping", "pre-bundle", "post-oracle"])
def test_notes_are_optional_sentences_at_every_stage(stage: Stage) -> None:
    without = _check(GOOD_SPECS, stage)
    with_notes = _check(GOOD_SPECS + NOTES, stage)

    assert "key-missing" not in _fail_codes(without)
    assert with_notes.failed is False


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ("value: keep coal online\n    why: a string", "key-shape"),
        ("value: []\n    why: nothing yet", "value-empty"),
    ],
)
def test_notes_that_are_not_a_list_of_sentences_fail(bad: str, code: str) -> None:
    assert code in _fail_codes(_check(GOOD_SPECS + f"  notes:\n    {bad}\n"))


# --- no profile -------------------------------------------------------------------

_CORE = ("question", "model", "scenarios", "extraction", "policy")


def _only(*ids: str) -> str:
    doc = yaml.safe_load(GOOD_SPECS)
    doc["keys"] = {k: v for k, v in doc["keys"].items() if k in ids}
    return yaml.safe_dump(doc)


def test_unprofiled_pre_bundle_needs_only_the_core_keys() -> None:
    text = _only(*_CORE)

    assert _check(text, profile=None).failed is False
    assert "key-missing" in _fail_codes(_check(text))


def test_a_profiled_key_still_type_checks_without_a_profile() -> None:
    verdict = _check(GOOD_SPECS.replace("value: 5", "value: lots"), profile=None)

    assert "key-shape" in _fail_codes(verdict)


def test_cross_key_rules_stay_quiet_unprofiled() -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]").replace(
        "value: [DE]", "value: all"
    )

    codes = _fail_codes(_check(text, profile=None))

    assert "horizons-foresight" not in codes
    assert "nodes-below-countries" not in codes


def test_eur_cross_key_messages_name_the_profile() -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]").replace(
        "value: [DE]", "value: all"
    )

    msgs = {f.code: f.msg for f in _check(text).findings if f.level == "fail"}

    assert "PyPSA-Eur solves one year overnight" in msgs["horizons-foresight"]
    assert "PyPSA-Eur needs at least one node" in msgs["nodes-below-countries"]
    assert "40 for its full country set" in msgs["nodes-below-countries"]


@pytest.mark.parametrize("bad", ["no_such_key", "question"])
def test_a_profile_naming_an_unknown_or_core_key_fails_the_import_check(
    bad: str,
) -> None:
    assert EUR is not None
    broken = EUR.model_copy(update={"specs": SpecsRules(keys=(bad,))})

    with pytest.raises(ValueError, match=bad):
        check_profile_keys({"x": broken})


def test_a_profile_listing_sectors_extends_the_sectors_key() -> None:
    key = next(k for k in KEYS if k.id == "sectors")
    assert key.values is None

    assert key_for_profile(key, EUR).values == (
        POWER_ONLY,
        "transport",
        "heating",
        "biomass",
        "industry",
        "shipping",
        "aviation",
        "agriculture",
        "fossil_fuels",
    )
    assert key_for_profile(key, None) is key


def test_sectors_are_free_text_without_a_profile() -> None:
    text = GOOD_SPECS.replace("value: all", "value: [heat]")

    assert _check(text, profile=None).failed is False


def test_sectors_are_free_text_when_the_profile_lists_none() -> None:
    assert EUR is not None
    bare = EUR.model_copy(update={"specs": SpecsRules(keys=(*EUR.specs.keys,))})

    assert (
        _check(GOOD_SPECS.replace("value: all", "value: [heat]"), profile=bare).failed
        is False
    )
    assert (
        _check(
            GOOD_SPECS.replace("value: all", "value: [electricity]"), profile=bare
        ).failed
        is False
    )


def test_a_config_path_naming_a_core_key_fails_the_import_check() -> None:
    assert EUR is not None
    broken = EUR.model_copy(
        update={"specs": SpecsRules(keys=(), config_paths={"question": "a.b"})}
    )

    with pytest.raises(ValueError, match="question"):
        check_profile_keys({"x": broken})


# --- specs_block ------------------------------------------------------------------


def _line(block: str, key: str) -> str:
    return next(row for row in block.splitlines() if row.startswith(f"{key} ("))


def test_specs_block_lists_every_vocabulary_key_with_its_requirement() -> None:
    block = specs_block({}, EUR)

    for key in KEYS:
        assert _line(block, key.id)
    assert "required before bundle" in _line(block, "topic_card")
    assert "optional" in _line(block, "notes")
    assert "optional" in _line(specs_block({}, None), "topic_card")


def test_specs_block_names_the_config_path_and_the_sector_toggles() -> None:
    block = specs_block({}, EUR)

    assert "[config: clustering.cluster_network.n_clusters]" in _line(
        block, "spatial_resolution"
    )
    sectors = _line(block, "sectors")
    assert "[values: electricity | transport | heating" in sectors
    assert f"[config: {EUR.specs.config_paths['sectors']}.<toggle>]" in sectors
    assert "[config: costs.emission_prices.co2]" in _line(block, "carbon_price")
    assert "config:" not in specs_block({}, None)


def test_specs_block_renders_the_settled_entries() -> None:
    block = specs_block(_specs(GOOD_SPECS), EUR)

    settled = block.split("Settled:\n", 1)[1].splitlines()
    assert settled[0].startswith("question: What is the cheapest way")
    assert 'countries: ["DE"] -- the user narrowed the study to Germany' in settled
    assert "spatial_resolution: 5 -- five nodes keep the solve laptop-sized" in settled
    assert len(settled) == len(_specs(GOOD_SPECS))


def test_specs_block_without_entries_says_nothing_settled() -> None:
    assert specs_block({}, EUR).splitlines()[-1] == "Settled: nothing yet"
    assert re.search(r"^Settled:", specs_block({}, EUR), re.M)


def test_required_keys_are_the_pre_bundle_keys_in_order() -> None:
    assert required_keys(None) == (
        "question",
        "model",
        "scenarios",
        "extraction",
        "policy",
    )


def test_required_keys_include_a_profiled_key_only_when_listed() -> None:
    assert EUR is not None
    assert required_keys(EUR) == (
        "question",
        "model",
        "countries",
        "topic_card",
        "sectors",
        "carriers",
        "foresight",
        "planning_horizons",
        "spatial_resolution",
        "temporal_resolution",
        "scenarios",
        "emissions_target",
        "carbon_price",
        "extraction",
        "policy",
    )
