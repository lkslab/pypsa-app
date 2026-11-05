"""check_bundle: the merged verdict of the three pure checks."""

import uuid
from typing import Any

from knowledge import Carrier, CarrierBook, CarrierSection, KnowledgeError
from pypsa_app.backend.services.study.bundle import check_bundle
from tests.support.study import make_bundle, make_change

KEY = "renewable.onwind.capacity_per_sqkm"
DEFAULT_CFG: dict[str, Any] = {"renewable": {"onwind": {"capacity_per_sqkm": 3.0}}}


class NoCards:
    def carrier(
        self, slug: str, book: CarrierBook | None = None
    ) -> tuple[Carrier, CarrierSection]:
        msg = f"no card '{slug}'"
        raise KnowledgeError(msg)


def test_a_clean_bundle_passes_every_check() -> None:
    bundle = make_bundle(make_change(rung="L0", book="specs", card="countries"))

    verdict = check_bundle(
        bundle,
        prior_run_ids=[],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=lambda _token: ["scripts/a.py"],
        settled={"countries": ["DE"]},
        cards=NoCards(),
        workflow_sha=None,
    )

    assert verdict.checker == "bundle"
    assert verdict.failed is False
    assert {f.code for f in verdict.findings} == {
        "key-exists",
        "live-consumer",
        "specs-citation",
    }


def test_the_merged_verdict_carries_the_findings_of_all_three_checkers() -> None:
    bundle = make_bundle(
        make_change(rung="L2", book="specs", card="countries"),
        make_change("renewable.onwind.typo", 1, rung="L0"),
    )

    verdict = check_bundle(
        bundle,
        prior_run_ids=[uuid.uuid4()],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=lambda _token: [],
        settled={},
        cards=NoCards(),
        workflow_sha=None,
    )

    codes = {f.code for f in verdict.findings if f.level == "fail"}
    assert codes == {
        "rung-not-config",  # cross-field
        "trigger-missing",  # cross-field
        "key-not-in-schema",  # config-static
        "dead-key",  # config-static
        "specs-key-unsettled",  # citations
        "citation-unresolvable",  # citations
    }
    assert verdict.failed is True


def test_without_cards_or_consumers_the_bundle_degrades_to_skips_and_warns() -> None:
    bundle = make_bundle(make_change(rung="L0"))

    verdict = check_bundle(
        bundle,
        prior_run_ids=[],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=None,
        settled={},
        cards=None,
        workflow_sha=None,
    )

    assert verdict.failed is False
    levels = {(f.level, f.code) for f in verdict.findings}
    assert ("warn", "no-model-checkout") in levels
    assert ("skip", "citation-skip") in levels
