"""check_config_static: does a bundle's config surface exist and get read?

Citations resolve against the existing tests/fixtures/knowledge/ tree (the
same fixture root test_agent_knowledge_tools.py uses): wind.yaml's pypsa-eur
section lists `renewable.onwind.capacity_per_sqkm` as a config key, and
flat.yaml is a verified v2 method.
"""

from pathlib import Path

import pytest

from pypsa_app.backend.referee.bundle import (
    Bundle,
    Change,
    ConfigChange,
    ConfigPayload,
    Iteration,
    Justification,
    MethodPayloadChange,
    MethodPayloadPayload,
    Trigger,
    VersionAnchor,
)
from pypsa_app.backend.referee.config_static import check_config_static

KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

CONSUMED_KEY = "renewable.onwind.capacity_per_sqkm"


def _bundle(changes: list[Change]) -> Bundle:
    return Bundle(
        schema_version="1",
        problem="test",
        model="pypsa-eur",
        version_anchor=VersionAnchor(ref="abc123", date="2026-01-01"),
        iterations=[Iteration(id=1, trigger=Trigger(kind="initial"), changes=changes)],
    )


def _config_change(
    key: str,
    value: object,
    *,
    book: str = "generation_conversion",
    recipe: str = "wind",
    rung: str = "L1",
) -> ConfigChange:
    return ConfigChange(
        kind="config",
        payload=ConfigPayload(key=key, value=value),
        justified_by=Justification(book=book, recipe=recipe, rung=rung),  # type: ignore[arg-type]
    )


@pytest.fixture
def model_root(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n"
    )
    (root / "scripts").mkdir()
    (root / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
    )
    return root


def _fail_codes(verdict: object) -> list[str]:
    return [f.code for f in verdict.findings if f.level == "fail"]  # type: ignore[attr-defined]


def test_consumed_key_with_compatible_value_passes(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert verdict.failed is False
    assert "key-exists" in [f.code for f in verdict.findings if f.level == "pass"]
    assert "live-consumer" in [f.code for f in verdict.findings if f.level == "pass"]


def test_unknown_dotted_key_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change("renewable.onwind.no_such_key", 1)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert "key-not-in-schema" in _fail_codes(verdict)


def test_type_mismatch_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, "not-a-number")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert "type-mismatch" in _fail_codes(verdict)


def test_key_present_but_ungrepped_fails_dead_key(model_root: Path) -> None:
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n  unused_leaf_token: 1\n"
    )
    bundle = _bundle([_config_change("renewable.unused_leaf_token", 2)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert "dead-key" in _fail_codes(verdict)


def test_citation_to_fixture_recipe_with_covering_lever_passes(
    model_root: Path,
) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert verdict.failed is False
    assert "lever-match" in [f.code for f in verdict.findings if f.level == "pass"]


def test_citation_to_missing_recipe_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, recipe="no-such-recipe")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert "citation-unresolvable" in _fail_codes(verdict)


def test_knowledge_root_none_yields_skips_and_no_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, None)

    assert verdict.failed is False
    assert "citation-skip" in [f.code for f in verdict.findings if f.level == "skip"]


def test_unfetched_knowledge_root_yields_skips_and_no_fails(
    model_root: Path, tmp_path: Path
) -> None:
    unfetched = tmp_path / "not-fetched-yet"
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, unfetched)

    assert verdict.failed is False
    assert "citation-skip" in [f.code for f in verdict.findings if f.level == "skip"]


def test_method_payload_change_defers_to_phase_4(model_root: Path) -> None:
    change = MethodPayloadChange(
        kind="method_payload",
        payload=MethodPayloadPayload(method="flat"),
        justified_by=Justification(book="methods", recipe="flat", rung="L4"),
    )
    bundle = _bundle([change])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert verdict.failed is False
    assert "payload-deferred" in [f.code for f in verdict.findings if f.level == "skip"]


def test_no_config_or_method_changes_is_a_skip(model_root: Path) -> None:
    from pypsa_app.backend.referee.bundle import CodeChange, CodePayload

    change = CodeChange(
        kind="code",
        payload=CodePayload(file="scripts/x.py", content="x = 1"),
        justified_by=Justification(
            book="generation_conversion", recipe="wind", rung="L2"
        ),
    )
    bundle = _bundle([change])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert verdict.failed is False
    skip_codes = [f.code for f in verdict.findings if f.level == "skip"]
    assert "no-config-changes" in skip_codes
