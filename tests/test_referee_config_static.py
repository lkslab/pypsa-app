"""check_config_static: does a bundle's config surface exist and get read?

Citations resolve against the existing tests/fixtures/knowledge/ tree (the
same fixture root test_agent_knowledge_tools.py uses), shaped like the real
zygon-knowledge cards: wind.yaml's pypsa-eur section carries a `levers` list
(`renewable.onwind.capacity_per_sqkm`, `renewable.onwind.potential`) and a
`boundary` ladder with only L1 on it. hydro.yaml carries levers but no
boundary ladder at all (an incomplete real-world card). flat.yaml is a
a method with sections for both models.
"""

import json
from pathlib import Path

import pytest

from pypsa_app.backend.referee.bundle import (
    Bundle,
    Change,
    ConfigChange,
    ConfigPayload,
    Iteration,
    Justification,
    Scenario,
    Trigger,
    VersionAnchor,
)
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.workflows.profile import get_profile

EUR = get_profile("pypsa-eur")
KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

CONSUMED_KEY = "renewable.onwind.capacity_per_sqkm"


def _bundle(
    changes: list[Change],
    *,
    scenarios: list[Scenario] | None = None,
    methods: list[str] | None = None,
) -> Bundle:
    return Bundle(
        schema_version="1",
        problem="test",
        model="pypsa-eur",
        version_anchor=VersionAnchor(ref="abc123", date="2026-01-01"),
        methods=methods or [],
        iterations=[
            Iteration(
                id=1,
                trigger=Trigger(kind="initial"),
                changes=changes,
                scenarios=scenarios or [],
            )
        ],
    )


def _config_change(
    key: str,
    value: object,
    *,
    book: str = "generation_conversion",
    card: str = "wind",
    rung: str = "L1",
) -> ConfigChange:
    return ConfigChange(
        kind="config",
        payload=ConfigPayload(key=key, value=value),
        justified_by=Justification(book=book, card=card, rung=rung),  # type: ignore[arg-type]
    )


@pytest.fixture
def model_root(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.default.yaml").write_text(
        "run:\n  name: ''\n"
        "countries: [AT, DE]\n"
        "clustering:\n  temporal:\n    averaging: false\n"
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n"
        "solving:\n  options:\n    load_shedding: false\n"
    )
    # The root mirrors pypsa-eur's own schema: open (additionalProperties
    # true) beside named properties, so a key the schema does not name is
    # admitted only when the default config carries it.
    (root / "config" / "schema.default.json").write_text(
        json.dumps(
            {
                "additionalProperties": True,
                "properties": {
                    "clustering": {
                        "properties": {
                            "temporal": {
                                "properties": {
                                    "averaging": {
                                        "anyOf": [
                                            {"const": False, "type": "boolean"},
                                            {"type": "string"},
                                        ]
                                    }
                                }
                            }
                        }
                    }
                },
            }
        )
    )
    (root / "scripts").mkdir()
    (root / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
        "countries = cfg['countries']\n"
        "avg = cfg['clustering']['temporal']['averaging']\n"
        "shed = cfg['solving']['options']['load_shedding']\n"
    )
    return root


def _fail_codes(verdict: object) -> list[str]:
    return [f.code for f in verdict.findings if f.level == "fail"]  # type: ignore[attr-defined]


def test_consumed_key_with_compatible_value_passes(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert verdict.failed is False
    assert "key-exists" in [f.code for f in verdict.findings if f.level == "pass"]
    assert "live-consumer" in [f.code for f in verdict.findings if f.level == "pass"]


def test_unknown_dotted_key_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change("renewable.onwind.no_such_key", 1)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" in _fail_codes(verdict)


def test_type_mismatch_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, "not-a-number")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "type-mismatch" in _fail_codes(verdict)


def test_key_present_but_ungrepped_fails_dead_key(model_root: Path) -> None:
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n  unused_leaf_token: 1\n"
    )
    bundle = _bundle([_config_change("renewable.unused_leaf_token", 2)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "dead-key" in _fail_codes(verdict)


def test_key_ending_in_a_non_word_character_is_live(model_root: Path) -> None:
    (model_root / "config" / "config.default.yaml").write_text(
        "sector:\n  industry_t:\n    heat500+:\n      hydrogen: true\n"
    )
    (model_root / "scripts").mkdir(exist_ok=True)
    (model_root / "scripts" / "prepare_heat.py").write_text(
        'menu = options["industry_t"]["heat500+"]\n'
    )
    bundle = _bundle(
        [_config_change("sector.industry_t.heat500+", {"hydrogen": False})]
    )

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT)

    assert "dead-key" not in _fail_codes(verdict)


def test_citation_to_fixture_carrier_with_covering_lever_passes(
    model_root: Path,
) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert verdict.failed is False
    assert "lever-match" in [f.code for f in verdict.findings if f.level == "pass"]


def test_citation_to_missing_carrier_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, card="no-such-carrier")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "citation-unresolvable" in _fail_codes(verdict)


def test_citation_of_a_non_carrier_book_fails_book_not_citable(
    model_root: Path,
) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, book="recipes")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "book-not-citable" in _fail_codes(verdict)
    message = next(f.msg for f in verdict.findings if f.code == "book-not-citable")
    assert "generation_conversion" in message
    assert "demand" in message


def test_citation_in_the_wrong_carrier_book_is_unresolvable(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, book="demand")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "citation-unresolvable" in _fail_codes(verdict)


def test_knowledge_root_none_yields_skips_and_no_fails(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, None, profile=EUR)

    assert verdict.failed is False
    assert "citation-skip" in [f.code for f in verdict.findings if f.level == "skip"]


def test_unfetched_knowledge_root_yields_skips_and_no_fails(
    model_root: Path, tmp_path: Path
) -> None:
    unfetched = tmp_path / "not-fetched-yet"
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, unfetched, profile=EUR)

    assert verdict.failed is False
    assert "citation-skip" in [f.code for f in verdict.findings if f.level == "skip"]


def test_lever_match_on_real_shaped_card_passes(model_root: Path) -> None:
    """wind.yaml's pypsa-eur section carries a real `levers: [{key: ...}]`
    list, not a flat list of strings -- lever_covers must read it."""
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, rung="L1")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert verdict.failed is False
    assert "lever-match" in [f.code for f in verdict.findings if f.level == "pass"]


def test_key_not_in_levers_warns_not_fails(model_root: Path) -> None:
    """Zygon semantics: an uncovered key WARNs, it never FAILs -- a lever may
    record a parent path, or the card may simply be incomplete."""
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n    clip_p_max_pu: 0.01\n"
    )
    (model_root / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
        "clip = cfg['renewable']['onwind']['clip_p_max_pu']\n"
    )
    bundle = _bundle(
        [_config_change("renewable.onwind.clip_p_max_pu", 0.02, rung="L1")]
    )

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert verdict.failed is False
    assert "not-in-levers" in [f.code for f in verdict.findings if f.level == "warn"]
    assert "not-in-levers" not in _fail_codes(verdict)


def test_rung_on_boundary_ladder_passes(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, rung="L1")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "rung-not-on-ladder" not in _fail_codes(verdict)


def test_rung_off_boundary_ladder_fails(model_root: Path) -> None:
    """wind.yaml's pypsa-eur boundary ladder only carries L1. L0 is a legal
    config rung (bundle.py's kind-rung matrix), but not on this ladder."""
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0, rung="L0")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "rung-not-on-ladder" in _fail_codes(verdict)


def test_card_without_boundary_warns_ladder_missing(model_root: Path) -> None:
    """hydro.yaml carries levers but no boundary ladder at all."""
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n"
        "  onwind:\n"
        "    capacity_per_sqkm: 3.0\n"
        "  hydro:\n"
        "    carriers: ['ror', 'PHS', 'hydro']\n"
    )
    (model_root / "scripts" / "add_electricity.py").write_text(
        "carriers = cfg['renewable']['hydro']['carriers']\n"
    )
    bundle = _bundle(
        [
            _config_change(
                "renewable.hydro.carriers",
                ["ror", "PHS"],
                book="generation_conversion",
                card="hydro",
                rung="L1",
            )
        ]
    )

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert verdict.failed is False
    assert "ladder-missing" in [f.code for f in verdict.findings if f.level == "warn"]


def test_non_mapping_default_config_warns_and_skips_key_checks(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").write_text("- a\n- b\n")
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "config-default-shape" in warn_codes
    assert "key-not-in-schema" not in _fail_codes(verdict)
    # The schema still admits the key (open root); with no usable default
    # there is no type check to run.
    assert "type-mismatch" not in _fail_codes(verdict)


def test_no_config_or_method_changes_is_a_skip(model_root: Path) -> None:
    from pypsa_app.backend.referee.bundle import CodeChange, CodePayload

    change = CodeChange(
        kind="code",
        payload=CodePayload(file="scripts/x.py", content="x = 1"),
        justified_by=Justification(
            book="generation_conversion", card="wind", rung="L2"
        ),
    )
    bundle = _bundle([change])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert verdict.failed is False
    skip_codes = [f.code for f in verdict.findings if f.level == "skip"]
    assert "no-config-changes" in skip_codes


# --- scenarios, methods, the specs book, the schema -----------------------


def test_scenario_changes_are_checked_too(model_root: Path) -> None:
    scenario = Scenario(
        name="a", changes=[_config_change("renewable.onwind.nope", 1.0)]
    )
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)], scenarios=[scenario])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    fails = [f for f in verdict.findings if f.code == "key-not-in-schema"]
    assert len(fails) == 1
    assert fails[0].msg.startswith("1/a/0:")


def test_a_schema_branch_admits_a_string_over_a_false_default(
    model_root: Path,
) -> None:
    change = _config_change(
        "clustering.temporal.averaging",
        "24h",
        book="specs",
        card="temporal_resolution",
        rung="L0",
    )

    verdict = check_config_static(
        _bundle([change]), model_root, KNOWLEDGE_ROOT, profile=EUR
    )

    assert "type-mismatch" not in _fail_codes(verdict)


def test_without_a_schema_the_false_default_rejects_a_string(
    model_root: Path,
) -> None:
    (model_root / "config" / "schema.default.json").unlink()
    change = _config_change(
        "clustering.temporal.averaging",
        "24h",
        book="specs",
        card="temporal_resolution",
        rung="L0",
    )

    verdict = check_config_static(
        _bundle([change]), model_root, KNOWLEDGE_ROOT, profile=EUR
    )

    assert "type-mismatch" in _fail_codes(verdict)


def test_a_specs_citation_is_not_resolved_against_a_card(model_root: Path) -> None:
    change = _config_change(
        "countries", ["DE"], book="specs", card="countries", rung="L0"
    )

    verdict = check_config_static(
        _bundle([change]), model_root, KNOWLEDGE_ROOT, profile=EUR
    )

    assert not verdict.failed
    assert "frame-citation" in [f.code for f in verdict.findings if f.level == "pass"]


def test_a_method_citation_must_be_declared_in_methods(model_root: Path) -> None:
    change = _config_change(
        "solving.options.load_shedding",
        True,  # noqa: FBT003 (the change's value)
        book="methods",
        card="load-shedding",
    )

    undeclared = check_config_static(
        _bundle([change]), model_root, KNOWLEDGE_ROOT, profile=EUR
    )
    declared = check_config_static(
        _bundle([change], methods=["load-shedding"]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )

    assert "method-not-declared" in _fail_codes(undeclared)
    assert "method-not-declared" not in _fail_codes(declared)


def test_method_entries_are_checked_against_the_default_config(
    model_root: Path,
) -> None:
    verdict = check_config_static(
        _bundle([_config_change(CONSUMED_KEY, 4.0)], methods=["load-shedding"]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )

    passes = [f.msg for f in verdict.findings if f.code == "key-exists"]
    assert any(m.startswith("methods/load-shedding/0:") for m in passes)
    assert not verdict.failed


def test_a_method_key_the_bundle_also_sets_warns(model_root: Path) -> None:
    change = _config_change(
        "solving.options.load_shedding",
        False,  # noqa: FBT003 (the change's value)
        book="methods",
        card="load-shedding",
    )

    verdict = check_config_static(
        _bundle([change], methods=["load-shedding"]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )

    warns = [f.code for f in verdict.findings if f.level == "warn"]
    assert "method-key-overridden" in warns


def test_a_method_with_a_prose_code_entry_fails_the_static_check(
    model_root: Path,
) -> None:
    verdict = check_config_static(
        _bundle([_config_change(CONSUMED_KEY, 4.0)], methods=["prose-code"]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )

    assert "method-not-executable" in _fail_codes(verdict)


def test_a_method_with_a_payload_entry_folds_its_config_entries(
    model_root: Path,
) -> None:
    verdict = check_config_static(
        _bundle([_config_change(CONSUMED_KEY, 4.0)], methods=["patched"]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )

    assert "method-not-executable" not in _fail_codes(verdict)
    assert "method-ok" in [f.code for f in verdict.findings if f.level == "pass"]


def test_layers_and_consumers_make_payload_keys_and_readers_visible(
    model_root: Path,
) -> None:
    """A staged submission's config fragment introduces a key and its staged
    rule text reads it, neither of which the checkout alone has."""
    layers = [{"zygon_extra": {"window": "none"}}]
    consumers = {
        "rules/zygon_extra.smk": 'w = config["zygon_extra"]["window"]\n',
        "docs/notes.md": "window window window\n",
    }
    bundle = _bundle(
        [
            ConfigChange(
                kind="config",
                payload=ConfigPayload(key="zygon_extra.window", value="hour"),
                justified_by=Justification(book="methods", card="flat", rung="L1"),
            )
        ],
        methods=["flat"],
    )

    without = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)
    staged = check_config_static(
        bundle,
        model_root,
        KNOWLEDGE_ROOT,
        layers=layers,
        consumers=consumers,
        profile=EUR,
    )
    layer_only = check_config_static(
        bundle, model_root, KNOWLEDGE_ROOT, layers=layers, profile=EUR
    )
    non_consumer = check_config_static(
        bundle,
        model_root,
        KNOWLEDGE_ROOT,
        layers=layers,
        consumers={"docs/notes.md": "window\n"},
        profile=EUR,
    )

    assert "key-not-in-schema" in _fail_codes(without)
    assert "key-not-in-schema" not in _fail_codes(staged)
    assert "dead-key" not in _fail_codes(staged)
    assert "live-consumer" in [f.code for f in staged.findings if f.level == "pass"]
    assert "key-not-in-schema" not in _fail_codes(layer_only)
    assert "dead-key" in _fail_codes(layer_only)
    assert "dead-key" in _fail_codes(non_consumer)


def test_anchor_mismatch_warns_when_the_checkout_differs(model_root: Path) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    drifted = check_config_static(
        bundle, model_root, KNOWLEDGE_ROOT, workflow_sha="ffffffffffffffff", profile=EUR
    )
    matching = check_config_static(
        bundle, model_root, KNOWLEDGE_ROOT, workflow_sha="308c7397", profile=EUR
    )

    assert "anchor-mismatch" in [f.code for f in drifted.findings if f.level == "warn"]
    assert "anchor-mismatch" not in [
        f.code for f in matching.findings if f.level == "warn"
    ]


# --- the schema walk (ported from main's #365 suite) -----------------------


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def _write_schema(model_root: Path, schema: dict[str, object]) -> None:
    (model_root / "config" / "schema.default.json").write_text(json.dumps(schema))


def test_schema_decides_key_not_in_schema(model_root: Path) -> None:
    _write_schema(
        model_root,
        {"type": "object", "properties": {"renewable": {"type": "object"}}},
    )
    bundle = _bundle([_config_change("renewable.onwind.capacity_per_sqkm", 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" in _fail_codes(verdict)
    assert "schema-skip" not in _codes(verdict, "skip")


def test_schema_resolves_refs_and_admits_keys_the_default_lacks(
    model_root: Path,
) -> None:
    _write_schema(
        model_root,
        {
            "type": "object",
            "$defs": {
                "onwind": {
                    "type": "object",
                    "properties": {
                        "capacity_per_sqkm": {"type": "number"},
                        "only_in_schema": {"type": "integer"},
                    },
                }
            },
            "properties": {
                "renewable": {
                    "type": "object",
                    "properties": {"onwind": {"$ref": "#/$defs/onwind"}},
                }
            },
        },
    )
    (model_root / "scripts" / "other.py").write_text("x = cfg['only_in_schema']\n")
    bundle = _bundle([_config_change("renewable.onwind.only_in_schema", 3)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" not in _fail_codes(verdict)
    assert "type-mismatch" not in _fail_codes(verdict)


def test_a_typed_schema_node_without_a_default_still_type_checks(
    model_root: Path,
) -> None:
    """A key the default config lacks used to escape the type check; the
    schema's own type now decides, so a string under a `number` node fails
    (iteration 2 of the Spain study wrote `"+10%"` into costs.overwrites)."""
    _write_schema(
        model_root,
        {
            "type": "object",
            "properties": {
                "costs": {
                    "type": "object",
                    "properties": {
                        "overwrites": {
                            "type": "object",
                            "additionalProperties": {
                                "type": "object",
                                "additionalProperties": {"type": "number"},
                            },
                        }
                    },
                }
            },
        },
    )
    (model_root / "scripts" / "costs.py").write_text("x = costs['solar-utility']\n")
    key = "costs.overwrites.investment.solar-utility"
    bad = check_config_static(
        bundle := _bundle([_config_change(key, "+10%")]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )
    del bundle
    good = check_config_static(
        _bundle([_config_change(key, 500.0)]), model_root, KNOWLEDGE_ROOT, profile=EUR
    )

    mismatches = [f for f in bad.findings if f.code == "type-mismatch"]
    assert len(mismatches) == 1
    assert "has no default" in mismatches[0].msg
    assert "number" in mismatches[0].msg
    assert "type-mismatch" not in _fail_codes(good)


def test_key_under_open_additional_properties_passes(model_root: Path) -> None:
    _write_schema(
        model_root,
        {
            "type": "object",
            "properties": {
                "renewable": {
                    "type": "object",
                    "properties": {
                        "onwind": {
                            "type": "object",
                            "additionalProperties": True,
                        }
                    },
                }
            },
        },
    )
    bundle = _bundle([_config_change("renewable.onwind.capacity_per_sqkm.deep", 1)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" not in _fail_codes(verdict)


def test_no_schema_skips_and_falls_back_to_the_default_config(
    model_root: Path,
) -> None:
    (model_root / "config" / "schema.default.json").unlink()
    bundle = _bundle([_config_change("renewable.onwind.no_such_key", 1)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "schema-skip" in _codes(verdict, "skip")
    assert "key-not-in-schema" in _fail_codes(verdict)


def test_schema_anyof_branch_admits_a_string_over_a_false_default(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n    averaging: false\n"
    )
    (model_root / "scripts" / "avg.py").write_text("a = cfg['averaging']\n")
    _write_schema(
        model_root,
        {
            "type": "object",
            "properties": {
                "renewable": {
                    "type": "object",
                    "properties": {
                        "onwind": {
                            "type": "object",
                            "properties": {
                                "averaging": {
                                    "anyOf": [{"type": "boolean"}, {"type": "string"}]
                                }
                            },
                        }
                    },
                }
            },
        },
    )
    bundle = _bundle([_config_change("renewable.onwind.averaging", "24h")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "type-mismatch" not in _fail_codes(verdict)


_OPEN_ROOT_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": True,
    "properties": {"renewable": {"type": "object"}},
}


def test_open_root_with_named_properties_rejects_a_typo_in_the_default(
    model_root: Path,
) -> None:
    _write_schema(model_root, _OPEN_ROOT_SCHEMA)
    bundle = _bundle([_config_change("renewablee.onwind.capacity_per_sqkm", 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" in _fail_codes(verdict)


def test_open_root_with_named_properties_admits_a_key_the_default_has(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\nextra:\n  knob: 1\n"
    )
    (model_root / "scripts" / "knob.py").write_text("k = cfg['knob']\n")
    _write_schema(model_root, _OPEN_ROOT_SCHEMA)
    bundle = _bundle([_config_change("extra.knob", 2)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" not in _fail_codes(verdict)


_OPEN_KNOB_DEFAULT = (
    "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n"
    "extra:\n  knob: 1\n  nested:\n    leaf: 1\n"
)


def test_open_door_key_is_type_checked_against_the_default(model_root: Path) -> None:
    (model_root / "config" / "config.default.yaml").write_text(_OPEN_KNOB_DEFAULT)
    (model_root / "scripts" / "knob.py").write_text("k = cfg['knob']\n")
    _write_schema(model_root, _OPEN_ROOT_SCHEMA)
    bundle = _bundle([_config_change("extra.knob", "text")])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "type-mismatch" in _fail_codes(verdict)


def test_open_door_rejects_a_deeper_segment_the_default_lacks(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").write_text(_OPEN_KNOB_DEFAULT)
    (model_root / "scripts" / "knob.py").write_text("k = cfg['typo']\n")
    _write_schema(model_root, _OPEN_ROOT_SCHEMA)
    bundle = _bundle([_config_change("extra.nested.typo", 1)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "key-not-in-schema" in _fail_codes(verdict)


def test_schema_const_branch_with_a_type_does_not_admit_other_strings(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").write_text(
        "renewable:\n  onwind:\n    capacity_per_sqkm: 3.0\n    n: 5\n"
    )
    (model_root / "scripts" / "n.py").write_text("a = cfg['n']\n")
    _write_schema(
        model_root,
        {
            "type": "object",
            "properties": {
                "renewable": {
                    "type": "object",
                    "properties": {
                        "onwind": {
                            "type": "object",
                            "properties": {
                                "n": {
                                    "anyOf": [
                                        {"type": "integer"},
                                        {"const": "all", "type": "string"},
                                    ]
                                }
                            },
                        }
                    },
                }
            },
        },
    )
    bad = check_config_static(
        _bundle([_config_change("renewable.onwind.n", "x")]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )
    good = check_config_static(
        _bundle([_config_change("renewable.onwind.n", "all")]),
        model_root,
        KNOWLEDGE_ROOT,
        profile=EUR,
    )

    assert "type-mismatch" in _fail_codes(bad)
    assert "type-mismatch" not in _fail_codes(good)


def test_corrupt_schema_fails_as_unparseable_not_missing(model_root: Path) -> None:
    (model_root / "config" / "schema.default.json").write_text("{not json")
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=EUR)

    assert "schema-unparseable" in _fail_codes(verdict)
    assert "schema-skip" not in _codes(verdict, "skip")


EUR_ROOT = Path(__file__).parent.parent / "workflows" / "pypsa-eur"


@pytest.mark.skipif(
    not (EUR_ROOT / "config" / "schema.default.json").is_file(),
    reason="pypsa-eur submodule not checked out",
)
def test_real_pypsa_eur_schema_rejects_top_level_typos() -> None:
    bundle = _bundle(
        [
            _config_change("countriess", ["DE"]),
            _config_change("electrcity.co2limit", 1.0),
        ]
    )

    verdict = check_config_static(bundle, EUR_ROOT, KNOWLEDGE_ROOT, profile=EUR)

    assert _fail_codes(verdict).count("key-not-in-schema") == 2


@pytest.mark.skipif(
    not (EUR_ROOT / "config" / "schema.default.json").is_file(),
    reason="pypsa-eur submodule not checked out",
)
def test_real_pypsa_eur_refuses_the_spain_study_cost_writes() -> None:
    """The two writes the Spain 2030 study's runner made for a "solar +10%"
    case, replayed against the real checkout: a `"+10%"` string under
    costs.overwrites (a runtime failure then) and the adjustments mapping
    with carrier and attribute swapped (silently ignored then). Both fail
    at the gate now."""
    card = {"book": "generation_conversion", "card": "wind", "rung": "L1"}
    string = _config_change(
        "costs.overwrites.investment.solar-utility",
        "+10%",
        **card,  # type: ignore[arg-type]
    )
    swapped = _config_change(
        "adjustments.electricity.factor",
        {"Generator": {"capital_cost": {"solar": 1.1, "solar-hsat": 1.1}}},
        **card,  # type: ignore[arg-type]
    )
    right = _config_change(
        "adjustments.electricity.factor",
        {
            "Generator": {
                "solar": {"capital_cost": 1.1},
                "solar-hsat": {"capital_cost": 1.1},
            }
        },
        **card,  # type: ignore[arg-type]
    )

    verdicts = [
        check_config_static(_bundle([change]), EUR_ROOT, KNOWLEDGE_ROOT, profile=EUR)
        for change in (string, swapped, right)
    ]

    assert "type-mismatch" in _fail_codes(verdicts[0])
    assert "cost-overwrite-value" in _fail_codes(verdicts[0])
    assert _fail_codes(verdicts[1]) == ["adjustment-shape", "adjustment-shape"]
    assert "swapped" in next(f.msg for f in verdicts[1].findings if f.level == "fail")
    assert not [c for c in _fail_codes(verdicts[2]) if c.startswith("adjustment")]
    assert "type-mismatch" not in _fail_codes(verdicts[2])


@pytest.mark.skipif(
    not (EUR_ROOT / "config" / "schema.default.json").is_file(),
    reason="pypsa-eur submodule not checked out",
)
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("sector.industry_t.endogen", True),
        ("sector.enhanced_geothermal.enable", True),
        ("sector.enhanced_geothermal.industry_heat.enable", True),
        ("sector.enhanced_geothermal.industry_heat.bands", ["heat100-200"]),
        ("sector.enhanced_geothermal.industry_heat.efficiency", 0.9),
        ("sector.enhanced_geothermal.industry_heat.surcharge", 10.0),
        ("sector.endogenous_sectors.enable", True),
        ("sector.endogenous_sectors.subsectors", ["steel"]),
        ("sector.steel_bof.pledge", False),
        ("sector.shipping_endogenous", True),
        ("sector.shipping_hydrogen", {2030: False, 2040: True}),
        ("industry.temporal_electricity_industry_load", True),
        ("industry.process_emissions_cc", False),
        ("waste.waste_to_energy", True),
        ("sector.e_biosng", True),
        ("sector.methanol.e_biomethanol", True),
        ("sector.methanol.biogas_to_methanol", True),
        ("sector.methanol.e_biogas_methanol", True),
        ("sector.methanol.grey_methanol", True),
        ("sector.methanol.blue_methanol", True),
        ("sector.use_biofuel_waste_heat", 0.5),
        ("sector.biogas_methanol.biogas_carbon_intensity", 0.32),
    ],
)
def test_real_pypsa_eur_accepts_the_industry_pathway_switches(
    key: str, value: object
) -> None:
    """The fork's endogenous industry, shipping, waste and biofuel-route switches
    are live keys of the pinned checkout: in its schema, of the right type, and read by
    a script (no dead key)."""
    verdict = check_config_static(
        _bundle([_config_change(key, value)]), EUR_ROOT, KNOWLEDGE_ROOT, profile=EUR
    )

    assert not [
        c
        for c in _fail_codes(verdict)
        if c in {"key-not-in-schema", "type-mismatch", "dead-key"}
    ]


def test_unprofiled_checks_a_key_against_the_installed_config(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").rename(
        model_root / "config" / "config.yaml"
    )
    bundle = _bundle([_config_change("renewable.onwind.no_such_key", 1)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=None)

    assert "key-not-in-schema" in _fail_codes(verdict)


def test_unprofiled_without_any_config_warns_and_never_fails(
    model_root: Path,
) -> None:
    (model_root / "config" / "config.default.yaml").unlink()
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=None)

    assert "config-default-missing" in _codes(verdict, "warn")
    assert verdict.failed is False


def test_unprofiled_carrier_citation_skips_instead_of_failing(
    model_root: Path,
) -> None:
    bundle = _bundle([_config_change(CONSUMED_KEY, 4.0)])

    verdict = check_config_static(bundle, model_root, KNOWLEDGE_ROOT, profile=None)

    skips = [f.msg for f in verdict.findings if f.code == "citation-skip"]
    assert any("no knowledge base covers this workflow" in m for m in skips)
    assert verdict.failed is False
