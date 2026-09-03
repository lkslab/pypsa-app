"""check_bundle: parse + structurally validate a bundle YAML, text-in verdict-out."""

from pypsa_app.backend.referee.bundle import KIND_RUNGS, Bundle, check_bundle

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
          recipe: heat-pumps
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
          recipe: heat-pumps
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
        "          recipe: heat-pumps\n          rung: L1\n",
        "          recipe: heat-pumps\n          rung: L4\n",
        1,
    )

    bundle, verdict = check_bundle(text)

    assert bundle is not None
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "kind-rung-mismatch" in fail_codes


def test_fail_lines_renders_zygon_format() -> None:
    text = VALID_BUNDLE.replace("  - id: 2\n", "  - id: 3\n")
    _, verdict = check_bundle(text)

    rendered = verdict.fail_lines()

    assert "[FAIL] iteration-ids:" in rendered
    assert rendered.splitlines()[-1].startswith("-- bundle: ")
