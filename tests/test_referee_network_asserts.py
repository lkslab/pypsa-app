"""check_network_asserts: did the folded bundle's cited carrier asserts hold
against a network?

Uses the same fixture knowledge tree as test_referee_config_static.py.
wind.yaml's pypsa-eur section carries an `asserts` block on the L1 boundary
variant, with one that holds on the committed eur_mini.nc fixture (onwind
generators exist), one that fails (no offwind-dc generators), one that
raises (a bogus DataFrame column), and one scoped to the prepared stage
only, dropped when checking solved.
"""

from pathlib import Path

import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.referee.bundle import (
    Bundle,
    Change,
    ConfigChange,
    ConfigPayload,
    Iteration,
    Justification,
    Trigger,
    VersionAnchor,
)
from pypsa_app.backend.referee.network_asserts import check_network_asserts
from pypsa_app.backend.referee.verdict import Verdict

KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
EUR_MINI = Path(__file__).parent / "fixtures" / "networks" / "eur_mini.nc"


@pytest.fixture(scope="module")
def network_record(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The eur_mini fixture written as a record, what the referee reads."""
    dest = tmp_path_factory.mktemp("eur-mini") / "eur_mini.record"
    write_network_record(pypsa.Network(str(EUR_MINI)), dest)
    return dest


def _bundle(changes: list[Change]) -> Bundle:
    return Bundle(
        schema_version="1",
        problem="test",
        model="pypsa-eur",
        version_anchor=VersionAnchor(ref="abc123", date="2026-01-01"),
        iterations=[Iteration(id=1, trigger=Trigger(kind="initial"), changes=changes)],
    )


def _config_change(
    key: str = "renewable.onwind.capacity_per_sqkm",
    value: object = 4.0,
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


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_wind_l1_citation_passes_and_fails_matching_asserts(
    network_record: Path,
) -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    assert "assert-pass" in _codes(verdict, "pass")
    fail_messages = [f.msg for f in verdict.findings if f.code == "assert-failed"]
    assert len(fail_messages) == 1
    assert "offshore DC wind generators should appear" in fail_messages[0]
    assert "offwind-dc" in fail_messages[0]


def test_assert_that_raises_yields_assert_error(network_record: Path) -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    error_messages = [f.msg for f in verdict.findings if f.code == "assert-error"]
    assert len(error_messages) == 1
    assert "AttributeError" in error_messages[0]


def test_knowledge_root_none_yields_only_citation_skip(network_record: Path) -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(bundle, network_record, "solved", None, "pypsa-eur")

    assert len(verdict.findings) == 1
    assert verdict.findings[0].level == "skip"
    assert verdict.findings[0].code == "citation-skip"


def test_prepared_only_assert_dropped_when_checking_solved(
    network_record: Path,
) -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    prepared_only = [
        f
        for f in verdict.findings
        if "prepared-only" in f.msg or "prepared" in f.msg.lower()
    ]
    # The prepared-only assert's check is identical to the passing solved one,
    # so it never surfaces as an extra pass or fail when checking solved.
    assert not any(f.code in ("assert-pass", "assert-failed") for f in prepared_only)


def test_prepared_stage_picks_up_prepared_only_assert(network_record: Path) -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(
        bundle, network_record, "prepared", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    # At prepared, the solved-only asserts are dropped for the prepared-only
    # one, so this still sees one pass and no solved-scoped findings.
    assert "assert-pass" in _codes(verdict, "pass")
    assert "assert-failed" not in _codes(verdict, "fail")
    assert "assert-error" not in _codes(verdict, "fail")


def test_duplicate_citations_evaluate_once(network_record: Path) -> None:
    bundle = _bundle(
        [_config_change(), _config_change(key="renewable.onwind.potential")]
    )

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    # Both changes cite the same book, card and rung, so this also covers
    # that duplicate config keys collapse in fold() to one entry.
    assert len(_codes(verdict, "pass")) == 1
    assert len([f for f in verdict.findings if f.code == "assert-failed"]) == 1


def test_no_current_record_fails() -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(bundle, None, "solved", KNOWLEDGE_ROOT, "pypsa-eur")

    fail_messages = [f.msg for f in verdict.findings if f.code == "network-missing"]
    assert fail_messages == ["the network has no current record"]


def test_corrupt_record_fails_unreadable(tmp_path: Path) -> None:
    bundle = _bundle([_config_change()])
    record = tmp_path / "broken.record"
    record.mkdir()
    (record / "manifest.json").write_text("not json")

    verdict = check_network_asserts(
        bundle, record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    assert "network-unreadable" in _codes(verdict, "fail")
    unreadable = next(f for f in verdict.findings if f.code == "network-unreadable")
    assert unreadable.msg == (
        "the stored record is malformed: its manifest could not be read"
    )
    assert str(tmp_path) not in unreadable.msg


def test_referee_never_loads_a_raw_network() -> None:
    # scenario_effects compares the workdir networks a submission produced,
    # which have no records yet; it is the one sanctioned raw load until the
    # record-only policy and the scenario-effects check are reconciled.
    referee = Path(__file__).parents[1] / "src/pypsa_app/backend/referee"
    offenders = [
        p.name
        for p in referee.glob("*.py")
        if p.name != "scenario_effects.py" and "pypsa.Network(" in p.read_text()
    ]
    assert offenders == []


def test_carrier_without_asserts_skips(network_record: Path) -> None:
    bundle = _bundle(
        [
            _config_change(
                key="renewable.hydro.carriers",
                value=["ror"],
                card="hydro",
            )
        ]
    )

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    assert "no-asserts" in _codes(verdict, "skip")
    assert verdict.failed is False


def test_no_changes_skips(network_record: Path) -> None:
    bundle = _bundle([])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    assert _codes(verdict, "skip") == ["no-changes"]


@pytest.mark.parametrize("stage", ["solved", "prepared"])
def test_unfetched_knowledge_root_yields_only_citation_skip(
    network_record: Path, tmp_path: Path, stage: str
) -> None:
    unfetched = tmp_path / "not-fetched-yet"
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(
        bundle, network_record, stage, unfetched, "pypsa-eur"
    )  # type: ignore[arg-type]

    assert len(verdict.findings) == 1
    assert verdict.findings[0].code == "citation-skip"


def test_non_carrier_citation_is_skipped_not_refused(network_record: Path) -> None:
    bundle = _bundle([_config_change(book="specs", card="emissions_target", rung="L0")])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    assert "book-not-citable" not in _codes(verdict, "fail")
    assert not _codes(verdict, "fail")


def test_non_carrier_citation_is_skipped_with_a_record(network_record: Path) -> None:
    bundle = _bundle([_config_change(book="specs", card="emissions_target")])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, "pypsa-eur"
    )

    assert "not-a-carrier-citation" in _codes(verdict, "skip")
    assert verdict.failed is False


def test_no_knowledge_model_skips(network_record: Path) -> None:
    bundle = _bundle([_config_change()])

    verdict = check_network_asserts(
        bundle, network_record, "solved", KNOWLEDGE_ROOT, None
    )

    assert verdict.failed is False
    assert "no knowledge base covers this workflow" in verdict.findings[0].msg
