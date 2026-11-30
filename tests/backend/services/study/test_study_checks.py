"""The pure bundle checks: cross-field, config-static and citations."""

import uuid
from pathlib import Path
from typing import Any

import pytest

from knowledge import (
    BoundaryRung,
    Carrier,
    CarrierBook,
    CarrierSection,
    KnowledgeError,
    Lever,
    VersionAnchor,
)
from pypsa_app.backend.schemas.study import (
    Trigger,
    Verdict,
)
from pypsa_app.backend.services.study.checks.citations import (
    check_citations,
    lever_covers,
)
from pypsa_app.backend.services.study.checks.config_static import (
    check_config_static,
    grep_consumers,
    schema_admits,
    type_compatible,
)
from pypsa_app.backend.services.study.checks.cross_field import check_cross_field
from tests.support.knowledge import fixture_knowledge
from tests.support.study import fail_codes, make_bundle, make_change

KEY = "renewable.onwind.capacity_per_sqkm"
DEFAULT_CFG: dict[str, Any] = {"renewable": {"onwind": {"capacity_per_sqkm": 3.0}}}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "renewable": {
            "type": "object",
            "properties": {
                "onwind": {
                    "type": "object",
                    "properties": {
                        "capacity_per_sqkm": {"type": "number"},
                        "averaging": {
                            "anyOf": [{"type": "boolean"}, {"type": "string"}]
                        },
                    },
                }
            },
        }
    },
}


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


# --- cross-field ------------------------------------------------------------------


def test_a_first_bundle_of_config_rungs_passes_cross_field() -> None:
    verdict = check_cross_field(make_bundle(make_change(rung="L0")), prior_run_ids=[])

    assert verdict.checker == "bundle"
    assert verdict.failed is False


def test_a_rung_beyond_config_fails() -> None:
    verdict = check_cross_field(make_bundle(make_change(rung="L2")), prior_run_ids=[])

    assert fail_codes(verdict) == ["rung-not-config"]
    assert "changes/0" in verdict.findings[0].msg


def test_a_trigger_is_required_from_the_second_run() -> None:
    verdict = check_cross_field(
        make_bundle(make_change()), prior_run_ids=[uuid.uuid4()]
    )

    assert fail_codes(verdict) == ["trigger-missing"]


def test_a_trigger_naming_a_prior_run_passes() -> None:
    prior = uuid.uuid4()
    trigger = Trigger(kind="refinement", prior_run_id=prior)

    verdict = check_cross_field(
        make_bundle(make_change(), trigger=trigger), prior_run_ids=[prior]
    )

    assert verdict.failed is False


def test_a_trigger_naming_an_unknown_run_fails() -> None:
    trigger = Trigger(kind="sensitivity", prior_run_id=uuid.uuid4())

    verdict = check_cross_field(
        make_bundle(make_change(), trigger=trigger), prior_run_ids=[uuid.uuid4()]
    )

    assert fail_codes(verdict) == ["trigger-run-unknown"]


def test_a_trigger_on_the_first_run_fails() -> None:
    trigger = Trigger(kind="refinement", prior_run_id=uuid.uuid4())

    verdict = check_cross_field(
        make_bundle(make_change(), trigger=trigger), prior_run_ids=[]
    )

    assert fail_codes(verdict) == ["trigger-unexpected"]


# --- config-static ----------------------------------------------------------------


def _consumers(files: dict[str, list[str]]) -> Any:
    return lambda token: files.get(token, [])


LIVE = _consumers({"capacity_per_sqkm": ["scripts/build_renewable_profiles.py"]})


def test_a_consumed_key_with_a_compatible_value_passes() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=DEFAULT_CFG, consumers=LIVE
    )

    assert verdict.checker == "config-static"
    assert verdict.failed is False
    assert {"key-exists", "live-consumer"} <= set(_codes(verdict, "pass"))
    assert "changes/0" in verdict.findings[0].msg


def test_a_key_missing_from_the_default_config_fails() -> None:
    verdict = check_config_static(
        [make_change("renewable.onwind.no_such_key", 1)],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=LIVE,
    )

    assert "key-not-in-schema" in fail_codes(verdict)


def test_a_type_mismatch_fails() -> None:
    verdict = check_config_static(
        [make_change(value="lots")],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=LIVE,
    )

    assert fail_codes(verdict) == ["type-mismatch"]


def test_a_key_nothing_reads_is_a_dead_key() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=DEFAULT_CFG, consumers=_consumers({})
    )

    assert fail_codes(verdict) == ["dead-key"]


def test_without_a_consumer_index_the_check_warns() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=DEFAULT_CFG, consumers=None
    )

    assert verdict.failed is False
    assert _codes(verdict, "warn") == ["no-model-checkout"]


def test_the_schema_decides_which_keys_exist() -> None:
    verdict = check_config_static(
        [make_change("renewable.offwind.x", 1)],
        schema=SCHEMA,
        default_cfg=DEFAULT_CFG,
        consumers=_consumers({"x": ["a.py"]}),
    )

    assert "key-not-in-schema" in fail_codes(verdict)


def test_a_schema_anyof_branch_admits_a_string_over_a_false_default() -> None:
    default = {"renewable": {"onwind": {"averaging": False}}}

    verdict = check_config_static(
        [make_change("renewable.onwind.averaging", "24h")],
        schema=SCHEMA,
        default_cfg=default,
        consumers=_consumers({"averaging": ["a.py"]}),
    )

    assert verdict.failed is False


def test_no_schema_and_no_default_checks_only_the_consumer() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=None, consumers=LIVE
    )

    assert verdict.failed is False


def test_each_change_is_addressed_by_its_index() -> None:
    verdict = check_config_static(
        [make_change(), make_change("renewable.onwind.no_such_key", 1)],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=LIVE,
    )

    failing = next(f for f in verdict.findings if f.level == "fail")
    assert failing.msg.startswith("changes/1:")


def test_schema_admits_a_real_key_and_rejects_a_typo() -> None:
    schema = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "clustering": {
                "type": "object",
                "properties": {
                    "cluster_network": {
                        "type": "object",
                        "properties": {"n_clusters": {"type": "integer"}},
                        "additionalProperties": False,
                    }
                },
            }
        },
    }
    default_cfg = {"clustering": {"cluster_network": {"n_clusters": 50}}}

    assert schema_admits(schema, "clustering.cluster_network.n_clusters", default_cfg)
    assert not schema_admits(
        schema, "clustering.cluster_network.n_cluster", default_cfg
    )


@pytest.mark.parametrize(
    ("default", "value", "ok"),
    [
        (3.0, 4, True),
        (True, 1, False),
        ("a", ["b", "c"], True),
        ("a", 2, False),
        (None, "x", True),
    ],
)
def test_type_compatible(default: object, value: object, *, ok: bool) -> None:
    assert type_compatible(default, value) is ok


def test_grep_consumers_finds_word_boundary_readers(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "a.py").write_text("x = cfg['capacity_per_sqkm']\n")
    (tmp_path / "scripts" / "b.py").write_text("y = capacity_per_sqkm_other\n")
    (tmp_path / "Snakefile").write_text("# nothing\n")

    assert grep_consumers(tmp_path, "capacity_per_sqkm") == ["scripts/a.py"]
    assert grep_consumers(tmp_path, "absent") == []


# --- citations --------------------------------------------------------------------


class FakeCards:
    """A resolver over canned carrier sections."""

    def __init__(self, section: CarrierSection | None = None) -> None:
        self.section = section

    def carrier(
        self, slug: str, book: CarrierBook | None = None
    ) -> tuple[Carrier, CarrierSection]:
        if self.section is None:
            msg = f"no card '{slug}' in {book}"
            raise KnowledgeError(msg)
        return fixture_knowledge().carrier("wind")[0], self.section


def _section(
    *,
    rungs: tuple[str, ...] = ("L1",),
    levers: tuple[str, ...] = (KEY,),
    ref: str = "abc123",
) -> CarrierSection:
    return CarrierSection(
        model="pypsa-eur",
        version_anchor=VersionAnchor(ref=ref, date="2026-01-01"),
        out_of_box={},
        levers=[Lever(key=k) for k in levers],
        boundary=[BoundaryRung(variant="v", rung=r) for r in rungs],  # type: ignore[arg-type]
    )


def test_without_cards_every_change_is_skipped() -> None:
    verdict = check_citations(
        [make_change(), make_change(book="specs", card="question")],
        settled={},
        cards=None,
        workflow_sha=None,
    )

    assert _codes(verdict, "skip") == ["citation-skip", "citation-skip"]
    assert verdict.failed is False


def test_a_settled_specs_key_passes() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="countries")],
        settled={"countries": ["DE"]},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert _codes(verdict, "pass") == ["specs-citation"]


def test_a_key_settled_to_null_counts_as_settled() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="carriers")],
        settled={"carriers": None},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert verdict.failed is False


def test_an_unsettled_specs_key_fails() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="countries")],
        settled={},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["specs-key-unsettled"]


def test_an_unknown_specs_key_fails() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="bogus")],
        settled={"bogus": 1},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["specs-key-unknown"]


def test_a_rung_on_the_ladder_with_a_covering_lever_passes() -> None:
    verdict = check_citations(
        [make_change()], settled={}, cards=FakeCards(_section()), workflow_sha=None
    )

    assert verdict.failed is False
    assert _codes(verdict, "pass") == ["lever-match"]


def test_a_rung_off_the_ladder_fails() -> None:
    verdict = check_citations(
        [make_change(rung="L0")],
        settled={},
        cards=FakeCards(_section()),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["rung-not-on-ladder"]


def test_a_card_without_a_ladder_warns() -> None:
    verdict = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(rungs=())),
        workflow_sha=None,
    )

    assert verdict.failed is False
    assert "ladder-missing" in _codes(verdict, "warn")


def test_a_key_outside_the_levers_warns() -> None:
    verdict = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(levers=("other.key",))),
        workflow_sha=None,
    )

    assert verdict.failed is False
    assert _codes(verdict, "warn") == ["not-in-levers"]


def test_an_unresolvable_card_fails() -> None:
    verdict = check_citations(
        [make_change()], settled={}, cards=FakeCards(None), workflow_sha=None
    )

    assert fail_codes(verdict) == ["citation-unresolvable"]


def test_a_mismatched_anchor_warns_and_a_prefix_is_silent() -> None:
    off = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(ref="abc123")),
        workflow_sha="ffff0000",
    )
    prefix = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(ref="abc1234def")),
        workflow_sha="abc1234",
    )
    unknown = check_citations(
        [make_change()], settled={}, cards=FakeCards(_section()), workflow_sha=None
    )

    assert "anchor-mismatch" in _codes(off, "warn")
    assert "anchor-mismatch" not in _codes(prefix, "warn")
    assert "anchor-mismatch" not in _codes(unknown, "warn")


def test_a_book_that_is_neither_specs_nor_a_carrier_fails() -> None:
    verdict = check_citations(
        [make_change(book="methods", card="flat")],
        settled={},
        cards=FakeCards(_section()),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["book-not-citable"]


def test_a_resolver_over_the_fixture_knowledge_tree() -> None:
    cards = fixture_knowledge()

    ok = check_citations([make_change()], settled={}, cards=cards, workflow_sha=None)
    off = check_citations(
        [make_change(rung="L0")], settled={}, cards=cards, workflow_sha=None
    )
    missing = check_citations(
        [make_change(card="nope")], settled={}, cards=cards, workflow_sha=None
    )

    assert ok.failed is False
    assert fail_codes(off) == ["rung-not-on-ladder"]
    assert fail_codes(missing) == ["citation-unresolvable"]


@pytest.mark.parametrize(
    ("key", "covered"),
    [
        ("a.b", "a.b"),
        ("a.b.c", "a.b"),
        ("a", "a.b"),
        ("a.bb", None),
        ("x", None),
    ],
)
def test_lever_covers_by_exact_or_prefix(key: str, covered: str | None) -> None:
    assert lever_covers([Lever(key="a.b")], key) == covered
