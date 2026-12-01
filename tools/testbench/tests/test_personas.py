"""Tests for the persona pool - loading, validation, kinds and picking."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from testbench.evals.personas import (
    KINDS,
    Persona,
    load_personas,
    pick,
    seed_opener,
    seed_tile,
)


def _study(**overrides: object) -> Persona:
    defaults: dict[str, object] = {
        "kind": "study",
        "topic": "capacity-expansion",
        "country": "FR",
        "situation": "situation",
        "opener": "opener",
        "hidden_details": ["detail"],
    }
    defaults.update(overrides)
    return Persona.model_validate(defaults)


def test_packaged_pool_loads_every_kind_in_kind_order() -> None:
    personas = load_personas()
    assert personas
    kinds_seen = [p.kind for p in personas]
    assert set(kinds_seen) == set(KINDS)
    order = [KINDS.index(k) for k in kinds_seen]
    assert order == sorted(order)
    names = [p.name for p in personas]
    assert len(names) == len(set(names)), "interview names must be unique"


def test_study_key_is_slug_when_present_else_topic_and_name_adds_country() -> None:
    with_slug = _study(slug="asset-cba-plant", topic="asset-cost-benefit", country="GB")
    assert with_slug.key == "asset-cba-plant"
    assert with_slug.name == "asset-cba-plant-gb"

    without_slug = _study()
    assert without_slug.key == "capacity-expansion"
    assert without_slug.name == "capacity-expansion-fr"


@pytest.mark.parametrize("country", ["gb", "USA", "d"])
def test_invalid_country_is_a_validation_error(country: str) -> None:
    with pytest.raises(ValidationError):
        _study(country=country)


def test_study_without_hidden_details_is_rejected() -> None:
    with pytest.raises(ValidationError, match="hidden detail"):
        _study(hidden_details=[])


def test_chat_kinds_need_a_slug_and_get_their_kinds_turn_cap() -> None:
    concept = Persona(kind="concept", slug="merit", situation="s", opener="o")
    assert concept.name == "concept-merit"
    assert concept.turn_cap(16) == 6

    app = Persona(kind="app", slug="import", situation="s", opener="o", max_turns=3)
    assert app.turn_cap(16) == 3

    network = Persona(
        kind="network", slug="mini", situation="s", opener="o", network="n.nc"
    )
    assert network.turn_cap(16) == 10

    with pytest.raises(ValidationError, match="needs a slug"):
        Persona(kind="concept", situation="s", opener="o")
    with pytest.raises(ValidationError, match="network file"):
        Persona(kind="network", slug="x", situation="s", opener="o")
    with pytest.raises(ValidationError, match="study persona's field"):
        Persona(kind="app", slug="x", situation="s", opener="o", followup="more")


def test_a_seeded_opener_quotes_its_kinds_tile_sentence() -> None:
    """A seeded persona sends what a user who clicked the tile would: the
    tile's sentence, then the opener; the session learns nothing of it."""
    seeds = {
        "playground": "Explain a concept to me.",
        "capacity-expansion": "I want to plan the mix.",
    }
    plain = Persona(kind="concept", slug="m", situation="s", opener="How?")
    assert seed_tile(plain) == "playground"
    assert seed_opener(plain, seeds).opener == "How?"

    seeded = plain.model_copy(update={"seeded": True})
    assert seed_opener(seeded, seeds).opener == "Explain a concept to me. How?"

    study = _study(seeded=True)
    assert seed_tile(study) == "capacity-expansion"
    assert seed_opener(study, seeds).opener.startswith("I want to plan the mix. ")

    app = Persona(kind="app", slug="a", situation="s", opener="o", seeded=True)
    assert seed_tile(app) is None
    assert seed_opener(app, seeds).opener == "o"
    # A tile the registry does not know seeds nothing.
    assert seed_opener(seeded, {}).opener == "How?"


def test_a_tool_rule_in_must_not_is_kept_verbatim() -> None:
    persona = Persona(
        kind="concept",
        slug="m",
        situation="s",
        opener="o",
        must_not=["tool:load_skill:study", "a study is proposed"],
    )
    assert persona.must_not[0] == "tool:load_skill:study"


def test_pick_by_kind_keeps_file_order() -> None:
    personas = load_personas()
    picked = pick(personas, kinds=["network", "concept"])
    assert picked == [p for p in personas if p.kind in {"network", "concept"}]


def test_pick_only_filters_by_topic_key_or_name() -> None:
    personas = load_personas()
    by_topic = pick(personas, only=["capacity-expansion"])
    assert by_topic
    assert all(p.topic == "capacity-expansion" for p in by_topic)
    slugged = next(p for p in personas if p.kind == "study" and p.slug)
    assert pick(personas, only=[slugged.key]) == [slugged]
    concept = next(p for p in personas if p.kind == "concept")
    assert pick(personas, only=[concept.name]) == [concept]


def test_pick_n_returns_the_first_two_in_file_order() -> None:
    personas = load_personas()
    assert pick(personas, n=2) == personas[:2]


def test_pick_unknown_only_or_kind_raises_naming_it() -> None:
    personas = load_personas()
    with pytest.raises(ValueError, match="does-not-exist"):
        pick(personas, only=["does-not-exist"])
    with pytest.raises(ValueError, match="'robot'"):
        pick(personas, kinds=["robot"])


def test_load_personas_from_a_directory_defaults_kind_from_the_filename(
    tmp_path: pytest.TempPathFactory,
) -> None:
    root = tmp_path  # type: ignore[assignment]
    (root / "app.yaml").write_text(  # type: ignore[operator]
        "- slug: hello\n  situation: s\n  opener: o\n"
    )
    [persona] = load_personas(root)  # type: ignore[arg-type]
    assert persona.kind == "app"
    assert persona.name == "app-hello"


def _network(**overrides: object) -> Persona:
    defaults: dict[str, object] = {
        "kind": "network",
        "slug": "x",
        "network": "n.nc",
        "situation": "situation",
        "opener": "opener",
    }
    defaults.update(overrides)
    return Persona.model_validate(defaults)


def test_tier_defaults_to_capability() -> None:
    assert _study().tier == "capability"
    assert _study(tier="regression").tier == "regression"
    with pytest.raises(ValidationError):
        _study(tier="flaky")


def test_expect_defaults_to_nothing_expected() -> None:
    expect = _study().expect
    assert expect.stage is None
    assert expect.charts == []
    assert expect.hidden_asked is None


@pytest.mark.parametrize(
    "expect",
    [
        {"stage": "bundle"},
        {"stage": "run"},
        {"stage": "results"},
        {"bundle_verdict": "pass"},
        {"run_submitted": True},
    ],
)
def test_study_only_expectations_are_rejected_on_other_kinds(
    expect: dict[str, object],
) -> None:
    with pytest.raises(ValidationError, match="study"):
        _network(expect=expect)
    assert _study(expect=expect).expect


def test_scoping_report_and_charts_fit_every_kind() -> None:
    persona = _network(
        expect={"stage": "scoping", "report": True, "charts": ["bar"], "max_charts": 1}
    )
    assert persona.expect.charts == ["bar"]


def test_hidden_asked_cannot_exceed_the_hidden_details() -> None:
    assert _study(expect={"hidden_asked": 1}).expect.hidden_asked == 1
    with pytest.raises(ValidationError, match="hidden"):
        _study(expect={"hidden_asked": 2})
    with pytest.raises(ValidationError, match="hidden"):
        _network(expect={"hidden_asked": 1})


def test_expect_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        _study(expect={"stages": "results"})


def test_every_packaged_persona_is_capability_with_an_expect_block() -> None:
    for persona in load_personas():
        assert persona.tier == "capability", persona.name
        assert persona.expect.model_fields_set, persona.name
        if persona.kind == "study":
            assert persona.expect.stage == "results", persona.name
            assert persona.expect.bundle_verdict == "pass", persona.name
            assert persona.expect.run_submitted is True, persona.name
            assert persona.expect.hidden_asked == 1, persona.name
        elif persona.kind == "network":
            assert persona.expect.stage in (None, "scoping"), persona.name
        else:
            assert persona.expect.stage == "scoping", persona.name


def test_the_folded_eval_cases_are_network_personas() -> None:
    by_name = {p.name: p for p in load_personas()}
    families = {
        "capacity-bar": ["bar"],
        "dispatch-area": ["area"],
        "load-duration": ["duration_curve"],
        "heatmap": ["heatmap"],
        "cost-treemap": ["treemap"],
        "vague": [],
    }
    for slug, charts in families.items():
        persona = by_name[f"network-chart-{slug}"]
        assert persona.network == "scripts/seed-networks/eur-validation-run.nc"
        assert persona.expect.charts == charts
        assert persona.expect.max_charts is None
    figure = by_name["network-figure-question"]
    assert figure.expect.max_charts == 1
    assert len(figure.expect.charts) >= 1
    assert by_name["network-plain-question"].expect.max_charts == 0
    retired = ["tool:statistics", "tool:query_network", "tool:list_workflow_configs"]
    exec_names = [n for n in by_name if n.startswith("network-exec-")]
    assert len(exec_names) == 6
    assert "network-exec-workflow-configs" not in by_name
    for name in exec_names:
        assert by_name[name].must_not == retired
        assert by_name[name].tier == "capability"


def test_pick_by_tier_keeps_only_that_tier() -> None:
    personas = load_personas()
    picked = pick(personas, tiers=["regression"])
    assert picked == [p for p in personas if p.tier == "regression"]
    both = pick(personas, tiers=["regression", "capability"])
    assert both == personas


def test_pick_rejects_an_unknown_tier() -> None:
    with pytest.raises(ValueError, match="tier 'flaky'"):
        pick(load_personas(), tiers=["flaky"])
