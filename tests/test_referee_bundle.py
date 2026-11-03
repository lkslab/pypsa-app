"""check_bundle: parse + structurally validate a bundle YAML, text-in verdict-out."""

import pytest

from pypsa_app.backend.referee.bundle import (
    KIND_RUNGS,
    Bundle,
    Justification,
    check_bundle,
    effective_scenarios,
    fold,
    fold_scenario,
    is_global_scenario_key,
    is_run_key,
    scenario_iteration_id,
)

VALID_BUNDLE = """
schema_version: "1"
problem: "What is the cheapest way to decarbonize heat in DE by 2040?"
model: pypsa-eur
version_anchor:
  ref: "abc123"
  date: "2026-08-01"
iterations:
  - id: 1
    trigger:
      kind: initial
    changes:
      - kind: config
        payload:
          key: "sector.heat_pump_sink_T"
          value: 55
        justified_by:
          book: generation_conversion
          card: heat-pumps
          rung: L1
    extraction: []
    run: null
  - id: 2
    trigger:
      kind: result-observation
      observed: "heat pump COP too low"
      source: "runs/001/heat_summary.csv"
    changes:
      - kind: config
        payload:
          key: "sector.heat_pump_sink_T"
          value: 60
          old_value: 55
        justified_by:
          book: generation_conversion
          card: heat-pumps
          rung: L1
        supersedes: "1/0"
    extraction:
      - script: "runs/002/extract_heat.py"
        outputs:
          - path: "heat_summary.csv"
            contract: "inline: columns=[year, demand_mwh]"
        justified_by:
          book: demand
          metric: heat-demand
    run:
      path: "runs/002/"
      status: ok
"""


def test_valid_bundle_parses_with_zero_fails() -> None:
    bundle, verdict = check_bundle(VALID_BUNDLE)

    assert isinstance(bundle, Bundle)
    assert verdict.failed is False
    assert bundle.problem.startswith("What is the cheapest way")
    assert len(bundle.iterations) == 2


def test_missing_required_field_fails_with_schema_finding_naming_loc() -> None:
    kept = [
        line for line in VALID_BUNDLE.splitlines() if not line.startswith("problem:")
    ]
    text = "\n".join(kept)

    bundle, verdict = check_bundle(text)

    assert bundle is None
    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert fail_codes == ["schema"]
    assert "problem" in verdict.findings[0].msg


def test_unparseable_yaml_fails_with_schema_finding() -> None:
    bundle, verdict = check_bundle("model: [unterminated")

    assert bundle is None
    assert verdict.failed is True
    assert verdict.findings[0].code == "schema"


def test_non_contiguous_iteration_ids_fail() -> None:
    text = VALID_BUNDLE.replace("  - id: 2\n", "  - id: 3\n")

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "iteration-ids" in fail_codes


def test_dangling_supersedes_fails() -> None:
    text = VALID_BUNDLE.replace('supersedes: "1/0"', 'supersedes: "1/5"')

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "supersedes-target" in fail_codes


def test_malformed_supersedes_format_fails() -> None:
    text = VALID_BUNDLE.replace('supersedes: "1/0"', 'supersedes: "first-change"')

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "supersedes-format" in fail_codes


def test_l4_justified_config_change_fails_rung_check() -> None:
    assert "L4" not in KIND_RUNGS["config"]
    text = VALID_BUNDLE.replace(
        "          card: heat-pumps\n          rung: L1\n",
        "          card: heat-pumps\n          rung: L4\n",
        1,
    )

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "kind-rung-mismatch" in fail_codes


_HOOK_DATA_CHANGE = """\
      - kind: data
        payload:
          target: "hooks/{stem}.py"
          source: "{stem}.py"
          key: "{key}"
        justified_by:
          book: generation_conversion
          card: geothermal
          rung: {rung}
"""


def _with_data_change(key: str, rung: str, stem: str = "cap_egs") -> str:
    """VALID_BUNDLE with one data change appended to iteration 1."""
    block = _HOOK_DATA_CHANGE.format(key=key, rung=rung, stem=stem)
    return VALID_BUNDLE.replace("    extraction: []\n    run: null\n", block, 1)


@pytest.mark.parametrize(
    ("key", "rung", "expected"),
    [
        ("solving.options.custom_extra_functionality", "L2", "pass"),
        ("solving.options.custom_extra_functionality", "L3", "pass"),
        ("solving.options.custom_extra_functionality", "L4", "fail"),
        ("solving.minmax", "L3", "pass"),
        ("solving.minmax", "L2", "fail"),
    ],
)
def test_a_hook_data_change_may_cite_l2_other_data_changes_only_l3(
    key: str, rung: str, expected: str
) -> None:
    """A data change pointing the solve hook at a staged file is a constraint
    on the optimisation, the ladder's L2 (runner.md); a replaced input table
    stays L3."""
    assert KIND_RUNGS["data"] == ("L3",)
    bundle, verdict = check_bundle(_with_data_change(key, rung))

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert ("kind-rung-mismatch" in fail_codes) is (expected == "fail")


def test_fail_lines_renders_zygon_format() -> None:
    text = VALID_BUNDLE.replace("  - id: 2\n", "  - id: 3\n")
    _, verdict = check_bundle(text)

    rendered = verdict.fail_lines()

    assert "[FAIL] iteration-ids:" in rendered
    assert rendered.splitlines()[-1].startswith("-- bundle: ")


def test_iteration_one_trigger_must_be_initial() -> None:
    text = VALID_BUNDLE.replace("      kind: initial\n", "      kind: user-request\n")

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "trigger-initial" in fail_codes


def test_only_iteration_one_may_be_initial() -> None:
    text = VALID_BUNDLE.replace(
        "      kind: result-observation\n", "      kind: initial\n"
    )

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "trigger-initial" in fail_codes


def test_result_observation_without_source_fails() -> None:
    text = VALID_BUNDLE.replace('      source: "runs/001/heat_summary.csv"\n', "")

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "trigger-source" in fail_codes


CODE_BUNDLE = """
schema_version: "1"
problem: "test"
model: pypsa-eur
version_anchor:
  ref: "abc123"
  date: "2026-08-01"
iterations:
  - id: 1
    trigger:
      kind: initial
    changes:
      - kind: code
        payload:
          file: "scripts/build_something.py"
          content: "print('v1')"
        justified_by:
          book: generation_conversion
          card: heat-pumps
          rung: L2
    extraction: []
    run: null
  - id: 2
    trigger:
      kind: result-observation
      observed: "bug found"
      source: "runs/001/log.txt"
    changes:
      - kind: code
        payload:
          file: "scripts/build_something.py"
          content: "print('v2')"
        justified_by:
          book: generation_conversion
          card: heat-pumps
          rung: L2
    extraction: []
    run: null
"""


def test_unsuperseded_code_revision_fails() -> None:
    bundle, verdict = check_bundle(CODE_BUNDLE)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "unsuperseded-revision" in fail_codes


def test_superseding_code_revision_passes() -> None:
    text = CODE_BUNDLE.replace(
        "          content: \"print('v2')\"\n",
        '          content: "print(\'v2\')"\n        supersedes: "1/0"\n',
    )

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "unsuperseded-revision" not in fail_codes


def test_invocation_with_extra_targets_and_verify_networks_round_trips() -> None:
    text = VALID_BUNDLE.replace(
        "iterations:",
        "invocation:\n"
        "  extra_targets:\n"
        '    - "results/networks/{clusters}/extra.nc"\n'
        "  verify_networks:\n"
        "    - stage: solved\n"
        '      path: "results/networks/{clusters}/solved.nc"\n'
        "iterations:",
    )

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    assert verdict.failed is False
    assert bundle.invocation is not None
    assert bundle.invocation.extra_targets == ["results/networks/{clusters}/extra.nc"]
    assert bundle.invocation.verify_networks[0].stage == "solved"
    assert bundle.invocation.verify_networks[0].path == (
        "results/networks/{clusters}/solved.nc"
    )
    assert bundle.invocation.targets is None
    assert bundle.invocation.replace_verify_networks is None


def _fail_msgs(verdict) -> list[str]:
    return [f.msg for f in verdict.findings if f.level == "fail"]


def test_an_invocation_inside_an_iteration_fails_naming_its_home() -> None:
    """The block is silently dropped otherwise, and with it the run's extra
    targets: the run then builds none of the method's heads."""
    text = VALID_BUNDLE.replace(
        "    extraction: []\n",
        "    extraction: []\n"
        "    invocation:\n"
        '      extra_targets: ["results/x/{a.b}.csv"]\n',
        1,
    )
    assert "    invocation:" in text

    bundle, verdict = check_bundle(text)

    assert bundle is None
    assert _fail_msgs(verdict) == [
        (
            "iterations.0.invocation: unknown key 'invocation'; "
            "invocation belongs at the bundle's top level, beside methods"
        )
    ]


def test_an_unknown_top_level_key_fails_the_schema() -> None:
    bundle, verdict = check_bundle(VALID_BUNDLE + "notes_handled: [x]\n")

    assert bundle is None
    assert _fail_msgs(verdict) == ["notes_handled: unknown key 'notes_handled'"]


def test_invocation_targets_not_a_list_fails_schema_naming_loc() -> None:
    text = VALID_BUNDLE.replace(
        "iterations:",
        "invocation:\n  targets: notalist\niterations:",
    )

    bundle, verdict = check_bundle(text)

    assert bundle is None
    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert fail_codes == ["schema"]
    assert "invocation.targets" in verdict.findings[0].msg


def test_invocation_replace_verify_networks_with_collected_stage_parses() -> None:
    text = VALID_BUNDLE.replace(
        "iterations:",
        "invocation:\n"
        "  replace_verify_networks:\n"
        "    - stage: collected\n"
        '      path: "results/zygon_collect/metric.csv"\n'
        "iterations:",
    )

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    assert verdict.failed is False
    assert bundle.invocation is not None
    replaced = bundle.invocation.replace_verify_networks
    assert replaced is not None
    assert replaced[0].stage == "collected"
    assert replaced[0].path == "results/zygon_collect/metric.csv"
    assert bundle.invocation.verify_networks == []


def test_fold_supersedes_and_collapses_config_last_write_wins() -> None:
    bundle, _ = check_bundle(VALID_BUNDLE)
    assert bundle is not None

    effective = fold(bundle)

    addrs = {addr for addr, _ in effective}
    assert addrs == {"2/0"}
    (_, change) = effective[0]
    assert change.payload.value == 60  # type: ignore[union-attr]


def test_fold_keeps_unsuperseded_code_changes() -> None:
    bundle, _ = check_bundle(CODE_BUNDLE)
    assert bundle is not None

    effective = fold(bundle)

    addrs = {addr for addr, _ in effective}
    assert addrs == {"1/0", "2/0"}


def test_fold_drops_superseded_code_change() -> None:
    text = CODE_BUNDLE.replace(
        "          content: \"print('v2')\"\n",
        '          content: "print(\'v2\')"\n        supersedes: "1/0"\n',
    )
    bundle, _ = check_bundle(text)
    assert bundle is not None

    effective = fold(bundle)

    addrs = {addr for addr, _ in effective}
    assert addrs == {"2/0"}


def _failures(text: str) -> list[str]:
    _, verdict = check_bundle(text)
    return [c.msg for c in verdict.findings if c.code == "schema"]


def test_unknown_key_in_iteration_fails_schema_and_names_it() -> None:
    text = VALID_BUNDLE.replace(
        "    extraction: []\n", "    bogus: 1\n    extraction: []\n", 1
    )
    bundle, _ = check_bundle(text)
    assert bundle is None
    assert any("unknown key 'bogus'" in m for m in _failures(text))


def test_misplaced_invocation_in_iteration_names_its_home() -> None:
    text = VALID_BUNDLE.replace(
        "    extraction: []\n", "    invocation: {}\n    extraction: []\n", 1
    )
    assert any(
        "unknown key 'invocation'" in m and "top level" in m for m in _failures(text)
    )


# The retired field name is kept on purpose: it must stay refused.
def test_justified_by_recipe_is_refused_with_card_hint() -> None:
    text = VALID_BUNDLE.replace(
        "          card: heat-pumps\n", "          recipe: heat-pumps\n", 1
    )
    msgs = _failures(text)
    assert any("unknown key 'recipe'" in m and "card" in m for m in msgs)
    assert any("card" in m and "Field required" in m for m in msgs)


def test_justification_dumps_the_card_key() -> None:
    jb = Justification(book="demand", card="load", rung="L1")

    assert jb.model_dump() == {"book": "demand", "card": "load", "rung": "L1"}


# --- scenarios, methods, reserved keys ---------------------------------------

_CHANGE = """
        - kind: config
          payload:
            key: "{key}"
            value: {value}
          justified_by:
            book: generation_conversion
            card: heat-pumps
            rung: L1
"""


def _scenario_bundle(scenarios: str, *, methods: str = "[]", extra: str = "") -> str:
    return f"""
schema_version: "1"
problem: "p"
model: pypsa-eur
version_anchor:
  ref: "abc123"
  date: "2026-08-01"
methods: {methods}
iterations:
  - id: 1
    trigger:
      kind: initial
    changes:
      - kind: config
        payload:
          key: "sector.heat_pump_sink_T"
          value: 55
        justified_by:
          book: generation_conversion
          card: heat-pumps
          rung: L1
{extra}
    scenarios:
{scenarios}
"""


TWO_SCENARIOS = """
      - name: reference
        changes: []
      - name: tight-cap
        changes:
        - kind: config
          payload:
            key: "co2_budget.upper.2040"
            value: 0.2
          justified_by:
            book: specs
            card: emissions_target
            rung: L0
        - kind: config
          payload:
            key: "co2_budget.upper.2040"
            value: 0.1
          justified_by:
            book: specs
            card: emissions_target
            rung: L0
"""


def test_scenarios_parse_and_fold_last_write_wins() -> None:
    bundle, verdict = check_bundle(_scenario_bundle(TWO_SCENARIOS, methods="[pathway]"))

    assert bundle is not None
    assert not verdict.failed
    assert bundle.methods == ["pathway"]
    scenarios = effective_scenarios(bundle)
    assert [s.name for s in scenarios] == ["reference", "tight-cap"]
    folded = fold_scenario(1, scenarios[1])
    assert [addr for addr, _ in folded] == ["1/tight-cap/1"]
    assert folded[0][1].payload.value == 0.1


def test_no_scenarios_is_an_empty_set() -> None:
    bundle, _ = check_bundle(VALID_BUNDLE)
    assert bundle is not None

    assert effective_scenarios(bundle) == []
    assert scenario_iteration_id(bundle) == 2
    assert bundle.methods == []


def test_newest_iteration_declaring_scenarios_wins() -> None:
    text = (
        _scenario_bundle(TWO_SCENARIOS).rstrip("\n")
        + """
  - id: 2
    trigger:
      kind: user-request
    changes: []
    scenarios:
      - name: only
        changes: []
  - id: 3
    trigger:
      kind: user-request
    changes: []
"""
    )
    bundle, verdict = check_bundle(text)

    assert bundle is not None
    assert not verdict.failed
    assert [s.name for s in effective_scenarios(bundle)] == ["only"]
    assert scenario_iteration_id(bundle) == 2


def test_duplicate_scenario_name_fails() -> None:
    scenarios = """
      - name: a
        changes: []
      - name: a
        changes: []
"""
    _bundle, verdict = check_bundle(_scenario_bundle(scenarios))

    assert "scenario-duplicate" in [f.code for f in verdict.findings]


def test_the_default_run_name_is_reserved_among_several_scenarios() -> None:
    scenarios = """
      - name: study
        changes: []
      - name: b
        changes: []
"""
    _bundle, verdict = check_bundle(_scenario_bundle(scenarios))

    assert "scenario-name-reserved" in [f.code for f in verdict.findings]


def test_a_single_scenario_may_use_the_default_run_name() -> None:
    scenarios = """
      - name: study
        changes: []
"""
    _bundle, verdict = check_bundle(_scenario_bundle(scenarios))

    assert "scenario-name-reserved" not in [f.code for f in verdict.findings]


def test_a_scenario_name_must_be_a_slug() -> None:
    scenarios = """
      - name: "Tight Cap"
        changes: []
"""
    bundle, verdict = check_bundle(_scenario_bundle(scenarios))

    assert bundle is None
    assert "schema" in [f.code for f in verdict.findings]


def test_a_scenario_change_cannot_supersede() -> None:
    scenarios = """
      - name: a
        changes:
        - kind: config
          payload:
            key: "co2_budget.upper.2040"
            value: 0.2
          justified_by:
            book: specs
            card: emissions_target
            rung: L0
          supersedes: "1/0"
"""
    _bundle, verdict = check_bundle(_scenario_bundle(scenarios))

    assert "scenario-supersedes" in [f.code for f in verdict.findings]


def test_run_keys_are_reserved_in_common_and_scenario_changes() -> None:
    text = """
schema_version: "1"
problem: "p"
model: pypsa-eur
version_anchor:
  ref: "abc123"
  date: "2026-08-01"
iterations:
  - id: 1
    trigger:
      kind: initial
    changes:
      - kind: config
        payload:
          key: "run.name"
          value: "mine"
        justified_by:
          book: specs
          card: question
          rung: L0
    scenarios:
      - name: a
        changes:
        - kind: config
          payload:
            key: "run.prefix"
            value: "x"
          justified_by:
            book: specs
            card: question
            rung: L0
"""
    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fails = [f for f in verdict.findings if f.code == "run-key-reserved"]
    assert len(fails) == 2
    assert is_run_key("run")
    assert is_run_key("run.name")
    assert not is_run_key("running.name")


def test_scenario_changes_may_not_set_keys_fixed_for_the_submission() -> None:
    scenarios = """
      - name: reference
        changes: []
      - name: later
        changes:
        - kind: config
          payload:
            key: "planning_horizons"
            value: [2050]
          justified_by:
            book: specs
            card: planning_horizons
            rung: L0
        - kind: config
          payload:
            key: "foresight"
            value: myopic
          justified_by:
            book: specs
            card: foresight
            rung: L0
        - kind: config
          payload:
            key: "data.osm_network_release"
            value: "v1"
          justified_by:
            book: specs
            card: question
            rung: L0
        - kind: config
          payload:
            key: "co2_budget.upper"
            value: {2040: 0.1}
          justified_by:
            book: specs
            card: emissions_target
            rung: L0
"""
    bundle, verdict = check_bundle(_scenario_bundle(scenarios))

    assert bundle is not None
    fails = [f for f in verdict.findings if f.code == "scenario-key-global"]
    assert [f.msg.split("'")[1] for f in fails] == [
        "planning_horizons",
        "foresight",
        "data.osm_network_release",
    ]
    assert is_global_scenario_key("data")
    assert not is_global_scenario_key("database.x")


def test_any_workflow_model_name_parses() -> None:
    bundle, verdict = check_bundle(
        VALID_BUNDLE.replace("model: pypsa-eur", "model: workflow")
    )

    assert verdict.failed is False
    assert bundle is not None
    assert bundle.model == "workflow"
