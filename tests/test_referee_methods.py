"""method_config_changes: the config entries cited method cards bring with them."""

from pathlib import Path

from pypsa_app.backend.referee.bundle import Bundle
from pypsa_app.backend.referee.methods import method_config_changes
from pypsa_app.backend.referee.verdict import Verdict

KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


def _bundle(methods: list[str], model: str = "pypsa-eur") -> Bundle:
    return Bundle.model_validate(
        {
            "schema_version": "1",
            "problem": "p",
            "model": model,
            "version_anchor": {"ref": "abc", "date": "2026-01-01"},
            "methods": methods,
            "iterations": [{"id": 1, "trigger": {"kind": "initial"}, "changes": []}],
        }
    )


def _codes(verdict: Verdict, level: str = "fail") -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def test_config_entries_become_changes_addressed_under_the_method() -> None:
    changes, verdict = method_config_changes(_bundle(["load-shedding"]), KNOWLEDGE_ROOT)

    assert not verdict.failed
    assert [addr for addr, _ in changes] == ["methods/load-shedding/0"]
    change = changes[0][1]
    assert change.payload.key == "solving.options.load_shedding"
    assert change.payload.value is True
    assert change.justified_by.book == "methods"
    assert change.justified_by.card == "load-shedding"
    assert "method-ok" in _codes(verdict, "pass")


def test_invocation_entries_are_notes_only() -> None:
    changes, _verdict = method_config_changes(
        _bundle(["load-shedding"]), KNOWLEDGE_ROOT
    )

    assert len(changes) == 1


def test_a_method_needing_a_payload_is_not_executable() -> None:
    changes, verdict = method_config_changes(_bundle(["patched"]), KNOWLEDGE_ROOT)

    assert changes == []
    fails = [f for f in verdict.findings if f.code == "method-not-executable"]
    assert len(fails) == 1
    assert "payload" in fails[0].msg
    assert "patched" in fails[0].msg


def test_an_unknown_method_is_unresolvable() -> None:
    _changes, verdict = method_config_changes(_bundle(["nope"]), KNOWLEDGE_ROOT)

    assert "citation-unresolvable" in _codes(verdict)


def test_a_method_without_a_section_for_the_model_is_unresolvable() -> None:
    _changes, verdict = method_config_changes(
        _bundle(["patched"], "pypsa-earth"), KNOWLEDGE_ROOT
    )

    assert "citation-unresolvable" in _codes(verdict)


def test_anchor_mismatch_warns_against_the_checkout_sha() -> None:
    _changes, matching = method_config_changes(
        _bundle(["load-shedding"]), KNOWLEDGE_ROOT, workflow_sha="abc123"
    )
    _changes, drifted = method_config_changes(
        _bundle(["load-shedding"]), KNOWLEDGE_ROOT, workflow_sha="ffffffff"
    )

    assert "anchor-mismatch" not in _codes(matching, "warn")
    assert "anchor-mismatch" in _codes(drifted, "warn")


def test_no_methods_is_empty_and_clean() -> None:
    changes, verdict = method_config_changes(_bundle([]), KNOWLEDGE_ROOT)

    assert changes == []
    assert verdict.findings == []
