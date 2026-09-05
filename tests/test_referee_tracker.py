"""check_tracker: the tracker.yaml contract, typed confirmed-only framing keys."""

from pathlib import Path

from pypsa_app.backend.referee.tracker import (
    check_tracker,
    settled_value,
    tracker_scaffold,
)
from pypsa_app.backend.referee.verdict import Verdict

GOOD_TRACKER = """
schema_version: "1"
keys:
  question:
    value: "What is the cheapest way to decarbonize heat in DE by 2040?"
    why: "the user's framing, kept verbatim"
  model:
    value: pypsa-eur
    why: "geography is Germany, in scope for eur"
  country:
    value: DE
    why: "study country confirmed by the user"
  topic_card:
    value: heat-decarbonisation
    why: "the one topic card the study runs on"
  foresight:
    value: overnight
    why: "single-year is the default, no pathway cited"
  planning_horizons:
    value: [2040]
    why: "single target year, matches overnight foresight"
  resolution_variant:
    value: default
    why: "no named variant agreed, baseline resolution"
  emissions_target:
    value: null
    why: "no target agreed yet, explicit absence"
  extraction:
    value: "system cost"
    why: "the number that answers the question"
"""


def _write(sdir: Path, text: str) -> None:
    (sdir / "tracker.yaml").write_text(text)


def _fail_codes(verdict: Verdict) -> list[str]:
    return [f.code for f in verdict.findings if f.level == "fail"]


def test_scaffold_passes_at_scoping(tmp_path: Path) -> None:
    _write(tmp_path, tracker_scaffold())

    verdict = check_tracker(tmp_path, "scoping")

    assert verdict.failed is False


def test_good_tracker_has_zero_fails_at_pre_bundle(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_TRACKER)

    verdict = check_tracker(tmp_path, "pre-bundle")

    assert verdict.failed is False


def test_nine_required_keys_empty_fails_at_pre_bundle_not_scoping(
    tmp_path: Path,
) -> None:
    _write(tmp_path, tracker_scaffold())

    scoping = check_tracker(tmp_path, "scoping")
    pre_bundle = check_tracker(tmp_path, "pre-bundle")

    assert scoping.failed is False
    assert pre_bundle.failed is True
    assert _fail_codes(pre_bundle).count("key-missing") == 9


def test_wrong_enum_value_for_foresight_fails(tmp_path: Path) -> None:
    text = GOOD_TRACKER.replace("value: overnight", "value: bogus")
    _write(tmp_path, text)

    verdict = check_tracker(tmp_path, "pre-bundle")

    assert verdict.failed is True
    assert "key-shape" in _fail_codes(verdict)


def test_why_at_25_words_fails(tmp_path: Path) -> None:
    long_why = " ".join(f"word{i}" for i in range(25))
    text = GOOD_TRACKER.replace(
        'why: "the user\'s framing, kept verbatim"',
        f'why: "{long_why}"',
    )
    _write(tmp_path, text)

    verdict = check_tracker(tmp_path, "pre-bundle")

    assert verdict.failed is True
    assert "why-too-long" in _fail_codes(verdict)


def test_extra_top_level_field_fails(tmp_path: Path) -> None:
    text = GOOD_TRACKER + "\nnotes: not part of the contract\n"
    _write(tmp_path, text)

    verdict = check_tracker(tmp_path, "scoping")

    assert verdict.failed is True
    assert "tracker-shape" in _fail_codes(verdict)


def test_baseline_disagreeing_with_resolution_variant_fails(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_TRACKER)
    (tmp_path / "baseline.txt").write_text("config.somevariant.yaml\n")

    verdict = check_tracker(tmp_path, "pre-bundle")

    assert verdict.failed is True
    assert "baseline-mismatch" in _fail_codes(verdict)


def test_missing_baseline_file_is_fine(tmp_path: Path) -> None:
    _write(tmp_path, GOOD_TRACKER)

    verdict = check_tracker(tmp_path, "pre-bundle")

    assert "baseline-mismatch" not in _fail_codes(verdict)


def test_empty_baseline_line_with_default_variant_is_consistent(
    tmp_path: Path,
) -> None:
    _write(tmp_path, GOOD_TRACKER)
    (tmp_path / "baseline.txt").write_text("\n")

    verdict = check_tracker(tmp_path, "pre-bundle")

    assert "baseline-mismatch" not in _fail_codes(verdict)


def test_non_mapping_keys_fails_tracker_shape(tmp_path: Path) -> None:
    _write(tmp_path, 'schema_version: "1"\nkeys: []\n')

    verdict = check_tracker(tmp_path, "scoping")

    assert verdict.failed is True
    assert "tracker-shape" in _fail_codes(verdict)


def test_baseline_content_without_variant_warns(tmp_path: Path) -> None:
    _write(tmp_path, tracker_scaffold())
    (tmp_path / "baseline.txt").write_text("config.somevariant.yaml\n")

    verdict = check_tracker(tmp_path, "scoping")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "baseline-mismatch" in warn_codes
    assert "baseline-mismatch" not in _fail_codes(verdict)


# --- settled_value ------------------------------------------------------------


def test_settled_value_returns_a_settled_string() -> None:
    assert settled_value(GOOD_TRACKER, "model") == "pypsa-eur"


def test_settled_value_returns_none_for_an_unsettled_key() -> None:
    assert settled_value(GOOD_TRACKER, "assumptions") is None


def test_settled_value_returns_none_on_garbage_yaml() -> None:
    assert settled_value("not: valid: yaml: [", "model") is None


def test_settled_value_returns_none_when_top_level_is_not_a_mapping() -> None:
    assert settled_value("- a\n- b\n", "model") is None


def test_settled_value_returns_none_when_keys_is_not_a_mapping() -> None:
    assert settled_value('schema_version: "1"\nkeys: []\n', "model") is None
