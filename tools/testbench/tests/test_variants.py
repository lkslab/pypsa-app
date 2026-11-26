"""Tests for persona templates: the slots a draw fills, its determinism and
the voice block the sim gets."""

from __future__ import annotations

import random

import pytest
from pydantic import ValidationError

from testbench.evals.personas import (
    TENACITY_NAMES,
    VOICE_NAMES,
    Persona,
    Variants,
    draw_variant,
    load_personas,
)
from testbench.evals.sim import (
    STUDY_RULES_ASSERTIVE,
    STUDY_RULES_COMPLIANT,
    TENACITIES,
    VOICES,
    build_persona,
)

TEMPLATE = {
    "kind": "study",
    "topic": "hydrogen-grid",
    "country": "DE",
    "situation": "You plan the grid of {country_name} for {year}.",
    "opener": "What should {country_name}'s grid look like in {year}?",
    "hidden_details": [
        "{country_name} only.",
        "About {nodes} regions, {resolution}.",
    ],
    "variants": {
        "country": ["DE", "NL"],
        "year": [2035, 2040],
        "nodes": [6, 10],
        "resolution": ["3h", "6h"],
        "levers": {
            "retrofit": ["Two cases: retrofit allowed versus new-build only."],
            "imports": ["Two cases: imports at 80 euros per MWh versus none."],
        },
    },
}

AGENDA = {
    "deliverable": [
        "the GW of pipeline in {country_name} for {year}",
        "the cost per TWh moved",
    ],
    "stance": ["Retrofit is obviously cheaper.", "Demand is inflated."],
    "pushes": {
        "storage": "Insist on salt-cavern storage in {country_name}.",
        "cap": "Ask for the {year} cap as a number.",
        "imports": "Insist imports show in TWh.",
    },
    "n_pushes": [1, 3],
}


def _template(**overrides: object) -> Persona:
    return Persona.model_validate({**TEMPLATE, **overrides})


def test_draw_fills_every_slot_and_records_the_draw() -> None:
    drawn = draw_variant(_template(), random.Random("seed"))

    assert drawn.variant is not None
    draw = drawn.variant
    assert draw["country"] in {"DE", "NL"}
    assert draw["year"] in {2035, 2040}
    assert 6 <= draw["nodes"] <= 10
    assert draw["resolution"] in {"3h", "6h"}
    assert draw["lever"] in {"retrofit", "imports"}
    assert draw["voice"] in VOICE_NAMES
    assert draw["template"] == "hydrogen-grid"
    assert drawn.country == draw["country"]
    assert "{" not in drawn.situation + drawn.opener + " ".join(drawn.hidden_details)
    assert str(draw["year"]) in drawn.opener
    assert any(f"About {draw['nodes']} regions" in d for d in drawn.hidden_details)
    assert drawn.variants is None
    assert drawn.voice == draw["voice"]


def test_draw_appends_the_levers_sentences_and_keeps_the_rest() -> None:
    drawn = draw_variant(_template(), random.Random("seed"))
    assert drawn.variant is not None
    lever = drawn.variant["lever"]
    expected = TEMPLATE["variants"]["levers"][lever][0]  # type: ignore[index]
    assert expected in drawn.hidden_details
    assert len(drawn.hidden_details) == 3


def test_draw_is_deterministic_per_seed_and_distinct_across_seeds() -> None:
    template = _template()
    first = draw_variant(template, random.Random("night-1"))
    again = draw_variant(template, random.Random("night-1"))
    other = draw_variant(template, random.Random("night-2"))

    assert first == again
    assert first.slug != other.slug
    assert first.name != other.name
    assert first.slug is not None
    assert first.slug.startswith("hydrogen-grid-")


def test_draw_without_agenda_slots_is_a_compliant_customer() -> None:
    drawn = draw_variant(_template(), random.Random("seed"))
    assert drawn.variant is not None
    assert not drawn.has_agenda
    assert drawn.pushes == []
    assert drawn.tenacity is None
    assert drawn.variant["pushes"] == []
    assert drawn.variant["deliverable"] is None
    text = build_persona(drawn, "satisfied", 0, drawn.voice)
    assert STUDY_RULES_COMPLIANT in text
    assert "What you need to walk away with" not in text
    assert "Never claim that something happened outside this conversation" in text


def test_draw_with_agenda_fills_and_records_deliverable_stance_and_pushes() -> None:
    template = _template(variants={**TEMPLATE["variants"], **AGENDA})  # type: ignore[dict-item]
    drawn = draw_variant(template, random.Random("seed"))

    assert drawn.has_agenda
    assert drawn.variant is not None
    draw = drawn.variant
    assert draw["deliverable"] in {0, 1}
    assert draw["stance"] in {0, 1}
    assert 1 <= len(draw["pushes"]) <= 3
    assert set(draw["pushes"]) <= {"storage", "cap", "imports"}
    assert len(set(draw["pushes"])) == len(draw["pushes"])
    assert draw["tenacity"] in TENACITY_NAMES
    assert drawn.deliverable == AGENDA["deliverable"][draw["deliverable"]].format(  # type: ignore[index]
        country_name=drawn.variant
        and {"DE": "Germany", "NL": "the Netherlands"}[draw["country"]],
        year=draw["year"],
    )
    assert drawn.stance == AGENDA["stance"][draw["stance"]]  # type: ignore[index]
    assert len(drawn.pushes) == len(draw["pushes"])
    assert "{" not in " ".join(drawn.pushes) + str(drawn.deliverable)
    assert drawn.tenacity == draw["tenacity"]


def test_agenda_draws_differ_across_seeds_and_replay_per_seed() -> None:
    template = _template(variants={**TEMPLATE["variants"], **AGENDA})  # type: ignore[dict-item]
    draws = [draw_variant(template, random.Random(f"s{i}")) for i in range(12)]
    assert len({tuple(d.pushes) for d in draws}) > 1
    assert len({d.stance for d in draws}) > 1
    assert draw_variant(template, random.Random("s3")) == draws[3]


def test_agenda_persona_text_carries_assertive_rules_pushes_and_tenacity() -> None:
    cand = _template(
        variants=None,
        deliverable="the GW number",
        stance="retrofit is cheap",
        pushes=["storage allowed", "cap as a number"],
        tenacity="stubborn",
    )
    text = build_persona(cand, "explore", 2, "blunt")
    assert STUDY_RULES_ASSERTIVE in text
    assert STUDY_RULES_COMPLIANT not in text
    assert "What you need to walk away with: the GW number" in text
    assert "Your opinion" in text
    assert "retrofit is cheap" in text
    assert "- storage allowed\n- cap as a number" in text
    assert "Never claim that something happened outside this conversation" in text
    assert "do not take the first no" in " ".join(text.split())
    assert "Do not reply CONFIRMED while an adjustment" in text
    assert VOICES["blunt"].strip() in text
    # The agenda comes before the closure block, the rules stay last.
    assert (
        text.index("walk away with") < text.index("LATE STAGE") < text.index("Rules:")
    )
    # The DONE and CONFIRMED rules survive for the interview's parser.
    assert "reply with the single word CONFIRMED" in text
    assert "reply with the single word DONE" in text


def test_agenda_without_pushes_or_tenacity_defaults_to_yielding() -> None:
    cand = _template(variants=None, deliverable="a number", pushes=["one push"])
    text = build_persona(cand, "satisfied", 0)
    assert TENACITIES["yielding"][:40] in text.replace("\n", " ")
    assert "Your opinion" not in text


def test_agenda_fields_are_a_study_personas_fields() -> None:
    with pytest.raises(ValidationError, match="study persona's fields"):
        Persona(kind="concept", slug="x", situation="s", opener="o", stance="s")
    with pytest.raises(ValidationError, match="tenacity must be one of"):
        _template(variants=None, pushes=["p"], tenacity="loud")


def test_variants_validate_the_agenda_slots() -> None:
    base: dict[str, object] = {
        "country": ["DE"],
        "year": [2040],
        "levers": {"a": ["x"]},
    }
    with pytest.raises(ValidationError, match="needs a sentence"):
        Variants(**base, pushes={"p": "  "})  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="never draws one"):
        Variants(**base, pushes={"p": "x"}, n_pushes=(0, 0))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="n_pushes must be a band"):
        Variants(**base, pushes={"p": "x"}, n_pushes=(3, 1))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="tenacity must be one of"):
        Variants(**base, tenacity=["loud"])  # type: ignore[arg-type]
    # A band wider than the pool draws the whole pool at most.
    spec = Variants(**base, pushes={"p": "x"}, n_pushes=(3, 3))  # type: ignore[arg-type]
    drawn = draw_variant(_template(variants=spec), random.Random(1))
    assert drawn.pushes == ["x"]


def test_draw_passes_a_fixed_persona_through() -> None:
    fixed = _template(variants=None)
    assert draw_variant(fixed, random.Random(1)) is fixed
    assert fixed.voice is None


def test_variants_validate_their_slots() -> None:
    with pytest.raises(ValidationError, match="two uppercase"):
        Variants(country=["de"], year=[2040], levers={"a": ["x"]})
    with pytest.raises(ValidationError, match="band"):
        Variants(country=["DE"], year=[2040], nodes=(10, 6), levers={"a": ["x"]})
    with pytest.raises(ValidationError, match="voice"):
        Variants(country=["DE"], year=[2040], levers={"a": ["x"]}, voice=["loud"])
    with pytest.raises(ValidationError, match="at least one sentence"):
        Variants(country=["DE"], year=[2040], levers={"a": []})
    with pytest.raises(ValidationError, match="study persona"):
        Persona(
            kind="concept",
            slug="x",
            situation="s",
            opener="o",
            variants={"country": ["DE"], "year": [2040], "levers": {"a": ["x"]}},
        )


def test_the_packaged_templates_draw_cleanly_for_every_slot() -> None:
    templates = [p for p in load_personas() if p.kind == "study" and p.variants]
    assert {p.topic for p in templates} == {
        "hydrogen-grid",
        "municipal-heat",
        "industrial-decarbonisation",
        "e-fuels",
        "carbon-management",
        "transport-electrification",
        "security-of-supply",
        "capacity-expansion",
    }
    assert {p.key for p in templates if p.topic == "capacity-expansion"} == {
        "geothermal-power"
    }
    assert {p.key for p in templates if p.topic == "industrial-decarbonisation"} == {
        "industrial-decarbonisation",
        "industry-steam-chempark",
        "industry-lowtemp-heatpumps",
        "industry-steel-eaf",
    }
    for template in templates:
        spec = template.variants
        assert spec is not None
        # Every door is an opinionated customer with a full agenda pool.
        assert len(spec.deliverable) >= 2, template.key
        assert len(spec.stance) >= 2, template.key
        assert len(spec.pushes) >= 4, template.key
        for index in range(12):
            drawn = draw_variant(template, random.Random(f"{template.key}-{index}"))
            text = " ".join(
                [
                    drawn.situation,
                    drawn.opener,
                    *drawn.hidden_details,
                    str(drawn.deliverable),
                    str(drawn.stance),
                    *drawn.pushes,
                ]
            )
            assert "{" not in text, (template.key, text)
            assert drawn.name.startswith(f"{template.key}-")
            assert drawn.has_agenda
            assert drawn.pushes
            assert drawn.tenacity in TENACITY_NAMES
            assert drawn.voice in {"blunt", "skeptical", "talkative"}
    # The six fixed study personas stay compliant customers.
    fixed = [p for p in load_personas() if p.kind == "study" and not p.variants]
    assert len(fixed) == 6
    assert not any(p.has_agenda for p in fixed)


def test_voice_block_joins_the_study_persona_text() -> None:
    cand = _template(variants=None)
    plain = build_persona(cand, "satisfied", 0)
    terse = build_persona(cand, "satisfied", 0, "terse")
    assert VOICES["terse"].strip() not in plain
    assert VOICES["terse"].strip() in terse
    # The rules stay last, after the manner.
    assert terse.index("Your manner") < terse.index("Rules:")
