"""check_specs: the specs.yaml contract, typed confirmed-only framing keys."""

import re
from pathlib import Path

import pytest
import yaml

from pypsa_app.backend.referee.specs import (
    KEYS,
    POWER_ONLY,
    check_profile_keys,
    check_specs,
    key_for_profile,
    runs_rewrite,
    settled_entries,
    settled_value,
    specs_scaffold,
)
from pypsa_app.backend.referee.verdict import Stage, Verdict
from pypsa_app.backend.workflows.profile import SpecsRules, get_profile

EUR = get_profile("pypsa-eur")

GOOD_SPECS = """
schema_version: "1"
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


def _write(sdir: Path, text: str) -> None:
    (sdir / "specs.yaml").write_text(text)


def _fail_codes(verdict: Verdict) -> list[str]:
    return [f.code for f in verdict.findings if f.level == "fail"]


def test_scaffold_passes_at_scoping(tmp_path: Path) -> None:
    _write(tmp_path, specs_scaffold(EUR))

    verdict = check_specs(tmp_path, "scoping", EUR)

    assert verdict.failed is False


def test_good_specs_has_zero_fails_at_pre_bundle(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_SPECS)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert verdict.failed is False


def test_fourteen_required_keys_empty_fails_at_pre_bundle_not_scoping(
    tmp_path: Path,
) -> None:
    _write(tmp_path, specs_scaffold(EUR))

    scoping = check_specs(tmp_path, "scoping", EUR)
    pre_bundle = check_specs(tmp_path, "pre-bundle", EUR)

    assert scoping.failed is False
    assert pre_bundle.failed is True
    assert _fail_codes(pre_bundle).count("key-missing") == 14


@pytest.mark.parametrize(
    "good", ["value: [electricity]", "value: [heating, transport]", "value: all"]
)
def test_sectors_are_all_electricity_or_the_coupled_sectors(
    tmp_path: Path, good: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: all", good))

    assert check_specs(tmp_path, "pre-bundle", EUR).failed is False


@pytest.mark.parametrize("bad", ["value: [heat]", "value: electricity", "value: []"])
def test_sectors_outside_the_vocabulary_fail(tmp_path: Path, bad: str) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: all", bad))

    codes = _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))

    assert "key-shape" in codes or "value-empty" in codes


def test_countries_all_is_the_model_default(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: all").replace(
        "value: 5\n", "value: 40\n"
    )
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert verdict.failed is False


@pytest.mark.parametrize(
    "bad", ["value: [de]", "value: [DEU]", "value: europe", "value: []"]
)
def test_countries_are_upper_case_iso2_codes_or_all(tmp_path: Path, bad: str) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: [DE]", bad))

    codes = _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))

    assert "key-shape" in codes or "value-empty" in codes


def test_fewer_nodes_than_countries_fails(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: [DE, AT, FR, PL, NL, BE]")
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert "nodes-below-countries" in _fail_codes(verdict)
    assert any("6 countries" in f.msg for f in verdict.findings)


def test_all_countries_on_pypsa_eur_needs_forty_nodes(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: all")

    _write(tmp_path, text)
    too_few = check_specs(tmp_path, "pre-bundle", EUR)
    _write(tmp_path, text.replace("value: 5\n", "value: 40\n"))
    enough = check_specs(tmp_path, "pre-bundle", EUR)

    assert "nodes-below-countries" in _fail_codes(too_few)
    assert "nodes-below-countries" not in _fail_codes(enough)


POLICY_VALUE = 'value: "the 2040 heat decarbonisation target, no subsidy in scope"'
CARRIERS_VALUE = "value: [air-source-heat-pump]"


@pytest.mark.parametrize(
    "good", ["value: [onshore-wind, battery-storage]", "value: null"]
)
def test_carriers_are_card_ids_or_an_explicit_none_in_particular(
    tmp_path: Path, good: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(CARRIERS_VALUE, good))

    assert check_specs(tmp_path, "pre-bundle", EUR).failed is False


@pytest.mark.parametrize("bad", ["value: onshore-wind", 'value: [""]', "value: 3"])
def test_carriers_shapes_that_are_not_a_list_fail(tmp_path: Path, bad: str) -> None:
    _write(tmp_path, GOOD_SPECS.replace(CARRIERS_VALUE, bad))

    assert "key-shape" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_an_empty_carriers_list_is_not_a_settled_key(tmp_path: Path) -> None:
    """None in particular is null with a why; [] is an unsettled entry."""
    _write(tmp_path, GOOD_SPECS.replace(CARRIERS_VALUE, "value: []"))

    assert "value-empty" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_carriers_is_due_at_pre_bundle_not_scoping(tmp_path: Path) -> None:
    without = GOOD_SPECS.replace(
        "  carriers:\n    " + CARRIERS_VALUE + "\n"
        '    why: "the technology the question hinges on"\n',
        "",
    )
    assert "carriers" not in without
    _write(tmp_path, without)

    assert check_specs(tmp_path, "scoping", EUR).failed is False
    assert check_specs(tmp_path, "pre-bundle", EUR).failed is True


@pytest.mark.parametrize("good", ['value: "the coal phase-out by 2038"', "value: null"])
def test_policy_is_the_users_words_or_an_explicit_null(
    tmp_path: Path, good: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(POLICY_VALUE, good))

    assert check_specs(tmp_path, "pre-bundle", EUR).failed is False


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ("value: [coal phase-out]", "key-shape"),
        ("value: 2038", "key-shape"),
        ('value: ""', "value-empty"),
    ],
)
def test_policy_shapes_that_are_not_a_sentence_fail(
    tmp_path: Path, bad: str, code: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(POLICY_VALUE, bad))

    assert code in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_policy_is_due_at_pre_bundle_not_scoping(tmp_path: Path) -> None:
    without = GOOD_SPECS.replace(
        "  policy:\n    " + POLICY_VALUE + "\n"
        '    why: "the user named the target; subsidies are out of scope"\n',
        "",
    )
    assert "policy" not in without
    _write(tmp_path, without)

    assert check_specs(tmp_path, "scoping", EUR).failed is False
    assert "key-missing" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


@pytest.mark.parametrize(
    "good", ["value: {2040: 0.2}", "value: {2030: 0.45, 2050: 0}", "value: null"]
)
def test_emissions_target_is_a_year_to_fraction_mapping_or_null(
    tmp_path: Path, good: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(UNCAPPED, good + '\n    why: "the agreed cap"'))

    assert check_specs(tmp_path, "pre-bundle", EUR).failed is False


@pytest.mark.parametrize(
    "bad",
    [
        'value: "80% below 1990 by 2040"',
        "value: {2040: 2}",
        'value: {"2040": 0.2}',
        "value: {1850: 0.2}",
        "value: {}",
    ],
)
def test_emissions_target_shapes_that_no_cap_can_express_fail(
    tmp_path: Path, bad: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(UNCAPPED, bad + '\n    why: "the agreed cap"'))

    codes = _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))

    assert "key-shape" in codes or "value-empty" in codes


def test_wrong_enum_value_for_foresight_fails(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: overnight", "value: bogus")
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert verdict.failed is True
    assert "key-shape" in _fail_codes(verdict)


def test_why_at_25_words_fails(tmp_path: Path) -> None:
    long_why = " ".join(f"word{i}" for i in range(25))
    text = GOOD_SPECS.replace(
        'why: "the user\'s framing, kept verbatim"',
        f'why: "{long_why}"',
    )
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert verdict.failed is True
    assert "why-too-long" in _fail_codes(verdict)


def test_extra_top_level_field_fails(tmp_path: Path) -> None:
    text = GOOD_SPECS + "\nnotes: not part of the contract\n"
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "scoping", EUR)

    assert verdict.failed is True
    assert "specs-shape" in _fail_codes(verdict)


def test_spatial_resolution_must_be_an_integer(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: 5\n", "value: five\n")
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert "key-shape" in _fail_codes(verdict)


def test_temporal_resolution_is_hourly_or_an_offset(tmp_path: Path) -> None:
    good = GOOD_SPECS.replace("value: 168h", "value: hourly")
    bad = GOOD_SPECS.replace("value: 168h", "value: weekly")
    _write(tmp_path, good)
    assert "key-shape" not in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))
    _write(tmp_path, bad)
    assert "key-shape" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


UNCAPPED = 'value: null\n    why: "the user wants an uncapped run"'
SCENARIOS_NULL = (
    'value: null\n    why: "one case: the question asks for a level, not a comparison"'
)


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
def test_scenarios_are_named_cases_with_what_each_varies(
    tmp_path: Path, good: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(SCENARIOS_NULL, good))

    assert check_specs(tmp_path, "pre-bundle", EUR).failed is False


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
def test_scenarios_that_are_not_a_comparison_list_fail(
    tmp_path: Path, bad: str
) -> None:
    _write(tmp_path, GOOD_SPECS.replace(SCENARIOS_NULL, bad))

    assert "key-shape" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_scenarios_is_due_at_pre_bundle_not_scoping(tmp_path: Path) -> None:
    without = GOOD_SPECS.replace("  scenarios:\n    " + SCENARIOS_NULL + "\n", "")
    assert "scenarios" not in without
    _write(tmp_path, without)

    assert check_specs(tmp_path, "scoping", EUR).failed is False
    assert "key-missing" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_malformed_country_code_is_named_in_the_message(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: [DE]", "value: [DEU]"))

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    assert any(f.code == "key-shape" and "'DEU'" in f.msg for f in verdict.findings)


def test_emissions_fraction_above_one_and_a_half_is_refused(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace(UNCAPPED, 'value: {2040: 1.6}\n    why: "cap"')
    _write(tmp_path, text)

    assert "key-shape" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_unsettled_cross_key_inputs_do_not_trigger_cross_checks(
    tmp_path: Path,
) -> None:
    text = GOOD_SPECS.replace("value: [DE]", "value: [DE, AT, FR]").replace(
        "value: 5\n", "value: five\n"
    )
    _write(tmp_path, text)

    codes = _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))

    assert "key-shape" in codes
    assert "nodes-below-countries" not in codes


def test_missing_specs_file_fails_specs_missing(tmp_path: Path) -> None:
    assert "specs-missing" in _fail_codes(check_specs(tmp_path, "scoping", EUR))


def test_unparseable_specs_fails_specs_unparseable(tmp_path: Path) -> None:
    _write(tmp_path, "keys: [unclosed\n")

    assert "specs-unparseable" in _fail_codes(check_specs(tmp_path, "scoping", EUR))


def test_other_schema_version_warns_specs_version(tmp_path: Path) -> None:
    _write(tmp_path, 'schema_version: "2"\nkeys: {}\n')

    verdict = check_specs(tmp_path, "scoping", EUR)

    assert verdict.failed is False
    assert any(
        f.level == "warn" and f.code == "specs-version" for f in verdict.findings
    )


def test_non_mapping_keys_fails_specs_shape(tmp_path: Path) -> None:
    _write(tmp_path, 'schema_version: "1"\nkeys: []\n')

    verdict = check_specs(tmp_path, "scoping", EUR)

    assert verdict.failed is True
    assert "specs-shape" in _fail_codes(verdict)


# --- settled_value ------------------------------------------------------------


def test_settled_value_returns_a_settled_string() -> None:
    assert settled_value(GOOD_SPECS, "model") == "pypsa-eur"


def test_settled_value_returns_none_for_an_unsettled_key() -> None:
    assert settled_value(GOOD_SPECS, "assumptions") is None


def test_settled_value_returns_none_on_garbage_yaml() -> None:
    assert settled_value("not: valid: yaml: [", "model") is None


def test_settled_value_returns_none_when_top_level_is_not_a_mapping() -> None:
    assert settled_value("- a\n- b\n", "model") is None


def test_settled_value_returns_none_when_keys_is_not_a_mapping() -> None:
    assert settled_value('schema_version: "1"\nkeys: []\n', "model") is None


def test_settled_entries_maps_every_settled_key() -> None:
    entries = settled_entries(GOOD_SPECS)

    assert entries["spatial_resolution"] == 5
    assert entries["emissions_target"] is None
    assert "assumptions" not in entries


def test_settled_entries_is_empty_on_garbage() -> None:
    assert settled_entries("- a\n") == {}


# ── notes ────────────────────────────────────────────────────────────────────


NOTES = (
    "  notes:\n    value: [keep coal online until 2030]\n    why: the user said so\n"
)


@pytest.mark.parametrize("stage", ["scoping", "pre-bundle", "post-oracle"])
def test_notes_are_optional_sentences_at_every_stage(
    tmp_path: Path, stage: Stage
) -> None:
    _write(tmp_path, GOOD_SPECS)
    without = check_specs(tmp_path, stage, EUR)
    _write(tmp_path, GOOD_SPECS + NOTES)
    with_notes = check_specs(tmp_path, stage, EUR)

    assert "key-missing" not in _fail_codes(without)
    assert with_notes.failed is False


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ("value: keep coal online\n    why: a string", "key-shape"),
        ("value: []\n    why: nothing yet", "value-empty"),
    ],
)
def test_notes_that_are_not_a_list_of_sentences_fail(
    tmp_path: Path, bad: str, code: str
) -> None:
    _write(tmp_path, GOOD_SPECS + f"  notes:\n    {bad}\n")

    assert code in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_scaffold_lists_notes_as_optional() -> None:
    line = next(row for row in specs_scaffold(EUR).splitlines() if "notes" in row)

    assert "optional" in line


# ── horizons against foresight ───────────────────────────────────────────────


def test_overnight_foresight_needs_exactly_one_horizon(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]"))

    assert "horizons-foresight" in _fail_codes(check_specs(tmp_path, "scoping", EUR))


def test_a_pathway_may_settle_several_horizons(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]").replace(
        "value: overnight", "value: myopic"
    )
    _write(tmp_path, text)

    assert "horizons-foresight" not in _fail_codes(
        check_specs(tmp_path, "scoping", EUR)
    )


# ── append-only runs ─────────────────────────────────────────────────────────


def _runs(*ids: str) -> str:
    body = "".join(f"      - {i}\n" for i in ids)
    return (
        f'schema_version: "1"\nkeys:\n  runs:\n    value:\n{body}    why: oracle runs\n'
    )


def test_runs_append_passes() -> None:
    assert runs_rewrite(_runs("a", "b"), _runs("a", "b", "c")) is None


def test_runs_first_settlement_and_unchanged_pass() -> None:
    assert runs_rewrite(specs_scaffold(EUR), _runs("a")) is None
    assert runs_rewrite(_runs("a"), _runs("a")) is None


@pytest.mark.parametrize(
    "new", [_runs("b", "a"), _runs("a"), _runs("a", "x"), _runs("x", "b")]
)
def test_runs_reorder_drop_and_replace_return_a_message(new: str) -> None:
    message = runs_rewrite(_runs("a", "b"), new)

    assert message is not None
    assert "runs" in message


def test_runs_rewrite_is_silent_when_the_old_side_has_no_settled_runs() -> None:
    assert runs_rewrite("keys: [unclosed", _runs("a")) is None
    assert runs_rewrite(specs_scaffold(EUR), specs_scaffold(EUR)) is None
    assert runs_rewrite(_runs(), _runs("a")) is None


@pytest.mark.parametrize(
    "new", ["keys: [unclosed", specs_scaffold(EUR), 'schema_version: "1"\n', "x: 1\n"]
)
def test_runs_dropped_or_unparsable_after_recording_returns_a_message(
    new: str,
) -> None:
    message = runs_rewrite(_runs("a", "b"), new)

    assert message is not None
    assert "runs" in message


# ── no profile ───────────────────────────────────────────────────────────────

_CORE = ("question", "model", "scenarios", "extraction", "policy")


def _only(*ids: str) -> str:
    doc = yaml.safe_load(GOOD_SPECS)
    doc["keys"] = {k: v for k, v in doc["keys"].items() if k in ids}
    return yaml.safe_dump(doc)


def test_unprofiled_pre_bundle_needs_only_the_core_keys(tmp_path: Path) -> None:
    _write(tmp_path, _only(*_CORE))

    assert check_specs(tmp_path, "pre-bundle", None).failed is False
    assert "key-missing" in _fail_codes(check_specs(tmp_path, "pre-bundle", EUR))


def test_a_profiled_key_still_type_checks_without_a_profile(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: 5", "value: lots"))

    assert "key-shape" in _fail_codes(check_specs(tmp_path, "pre-bundle", None))


def test_cross_key_rules_stay_quiet_unprofiled(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]").replace(
        "value: [DE]", "value: all"
    )
    _write(tmp_path, text)

    codes = _fail_codes(check_specs(tmp_path, "pre-bundle", None))

    assert "horizons-foresight" not in codes
    assert "nodes-below-countries" not in codes


def test_eur_cross_key_messages_name_the_profile(tmp_path: Path) -> None:
    text = GOOD_SPECS.replace("value: [2040]", "value: [2030, 2040]").replace(
        "value: [DE]", "value: all"
    )
    _write(tmp_path, text)

    verdict = check_specs(tmp_path, "pre-bundle", EUR)

    msgs = {f.code: f.msg for f in verdict.findings if f.level == "fail"}
    assert "PyPSA-Eur solves one year overnight" in msgs["horizons-foresight"]
    assert "PyPSA-Eur needs at least one node" in msgs["nodes-below-countries"]
    assert "40 for its full country set" in msgs["nodes-below-countries"]


def test_scaffold_marks_profiled_keys_optional_unprofiled() -> None:
    def flag(scaffold: str) -> str:
        return next(r for r in scaffold.splitlines() if "topic_card" in r)

    assert "REQUIRED" in flag(specs_scaffold(EUR))
    assert "optional" in flag(specs_scaffold(None))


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


def test_sectors_are_free_text_without_a_profile(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_SPECS.replace("value: all", "value: [heat]"))

    assert check_specs(tmp_path, "pre-bundle", None).failed is False


def test_sectors_are_free_text_when_the_profile_lists_none(tmp_path: Path) -> None:
    assert EUR is not None
    bare = EUR.model_copy(update={"specs": SpecsRules(keys=(*EUR.specs.keys,))})
    _write(tmp_path, GOOD_SPECS.replace("value: all", "value: [heat]"))

    assert check_specs(tmp_path, "pre-bundle", bare).failed is False
    _write(tmp_path, GOOD_SPECS.replace("value: all", "value: [electricity]"))
    assert check_specs(tmp_path, "pre-bundle", bare).failed is False


def test_a_config_path_naming_a_core_key_fails_the_import_check() -> None:
    assert EUR is not None
    broken = EUR.model_copy(
        update={"specs": SpecsRules(keys=(), config_paths={"question": "a.b"})}
    )

    with pytest.raises(ValueError, match="question"):
        check_profile_keys({"x": broken})


def _block(scaffold: str, key: str) -> list[str]:
    lines = scaffold.splitlines()
    start = next(i for i, r in enumerate(lines) if r.startswith(f"#   {key} "))
    end = next(
        (i for i in range(start + 1, len(lines)) if re.match(r"#   \S", lines[i])),
        len(lines),
    )
    return lines[start:end]


def test_eur_scaffold_names_the_config_path_and_the_sector_toggles() -> None:
    scaffold = specs_scaffold(EUR)

    assert "config: clustering.cluster_network.n_clusters" in " ".join(
        _block(scaffold, "spatial_resolution")
    )
    sectors = " ".join(" ".join(_block(scaffold, "sectors")).split())
    assert "values: electricity | transport | heating" in sectors
    assert "fossil_fuels" in sectors
    assert f"config: {EUR.specs.config_paths['sectors']}.<toggle>" in sectors


def test_unprofiled_scaffold_has_no_config_line() -> None:
    assert "config:" not in specs_scaffold(None)
