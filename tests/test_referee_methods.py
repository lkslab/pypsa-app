"""method_config_changes: the config entries cited method cards bring with them."""

import shutil
from pathlib import Path

from pypsa_app.backend.referee.bundle import Bundle
from pypsa_app.backend.referee.methods import (
    method_config_changes,
    method_payload_specs,
)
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


def test_a_method_with_a_payload_folds_its_config_entries() -> None:
    changes, verdict = method_config_changes(_bundle(["patched"]), KNOWLEDGE_ROOT)

    assert not verdict.failed
    assert [addr for addr, _ in changes] == ["methods/patched/0"]
    ok = [f for f in verdict.findings if f.code == "method-ok"]
    assert "and a payload" in ok[0].msg


def test_a_method_with_a_prose_code_entry_is_not_executable() -> None:
    changes, verdict = method_config_changes(_bundle(["prose-code"]), KNOWLEDGE_ROOT)

    assert changes == []
    fails = [f for f in verdict.findings if f.code == "method-not-executable"]
    assert len(fails) == 1
    assert "code" in fails[0].msg
    assert "ship it as a payload" in fails[0].msg


def test_payload_specs_resolve_own_and_shared_trees_once() -> None:
    specs, verdict = method_payload_specs(
        _bundle(["patched", "shared", "load-shedding"]), KNOWLEDGE_ROOT
    )

    assert not verdict.failed
    assert [(s.method, s.source) for s in specs] == [("patched", "patched")]
    assert specs[0].payload_dir == (
        KNOWLEDGE_ROOT / "methods" / "patched" / "payload" / "pypsa-eur"
    )
    assert "payload-shared" in _codes(verdict, "pass")


def test_payload_specs_fail_for_a_promised_tree_that_is_not_shipped() -> None:
    specs, verdict = method_payload_specs(_bundle(["no-tree"]), KNOWLEDGE_ROOT)

    assert specs == []
    fails = [f for f in verdict.findings if f.code == "payload-missing"]
    assert len(fails) == 1
    assert "no-tree" in fails[0].msg
    assert "not executable here" in fails[0].msg


def test_payload_specs_skip_a_method_the_config_check_already_reported() -> None:
    specs, verdict = method_payload_specs(_bundle(["nope"]), KNOWLEDGE_ROOT)

    assert specs == []
    assert verdict.findings == []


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


def test_year_keyed_values_keep_their_int_keys() -> None:
    """A `{2030: 0.25}` entry folds with int keys: JSON-mode dumping turned
    them into '2030', which sat beside the default's 2030 in the merged
    config and broke Snakemake's cache hashing on z3 (sorting int vs str)."""
    changes, verdict = method_config_changes(_bundle(["year-keyed"]), KNOWLEDGE_ROOT)

    assert not verdict.failed
    (addr, change) = changes[0]
    assert addr == "methods/year-keyed/0"
    assert change.payload.key == "sector.district_heating.progress"
    assert change.payload.value == {2030: 0.25, 2050: 1.0}
    assert all(isinstance(year, int) for year in change.payload.value)


def _payload_copy(tmp_path: Path) -> Path:
    """A knowledge root whose `patched` payload tree the test may break."""
    root = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE_ROOT, root)
    return root


def test_payload_specs_refuse_a_tree_that_still_ships_edits() -> None:
    specs, verdict = method_payload_specs(_bundle(["stale-format"]), KNOWLEDGE_ROOT)

    assert specs == []
    fails = [f for f in verdict.findings if f.code == "payload-stale-format"]
    assert len(fails) == 1
    assert "stale-format" in fails[0].msg
    assert "edits" in fails[0].msg


def test_payload_specs_refuse_a_tree_without_the_config_fragment(
    tmp_path: Path,
) -> None:
    root = _payload_copy(tmp_path)
    (root / "methods/patched/payload/pypsa-eur/config.yaml").unlink()

    specs, verdict = method_payload_specs(_bundle(["patched"]), root)

    assert specs == []
    fails = [f for f in verdict.findings if f.code == "payload-missing"]
    assert len(fails) == 1
    assert "patched" in fails[0].msg
    assert "config.yaml" in fails[0].msg


def test_payload_specs_refuse_a_tree_without_new_rules(tmp_path: Path) -> None:
    root = _payload_copy(tmp_path)
    shutil.rmtree(root / "methods/patched/payload/pypsa-eur/new/rules")

    specs, verdict = method_payload_specs(_bundle(["patched"]), root)

    assert specs == []
    fails = [f for f in verdict.findings if f.code == "payload-missing"]
    assert len(fails) == 1
    assert "patched" in fails[0].msg
    assert "new/rules" in fails[0].msg


def test_payload_specs_refuse_a_config_that_is_a_directory(tmp_path: Path) -> None:
    root = _payload_copy(tmp_path)
    config = root / "methods/patched/payload/pypsa-eur/config.yaml"
    config.unlink()
    config.mkdir()

    specs, verdict = method_payload_specs(_bundle(["patched"]), root)

    assert specs == []
    fails = [f for f in verdict.findings if f.code == "payload-missing"]
    assert len(fails) == 1
    assert "config.yaml" in fails[0].msg


def test_payload_specs_refuse_new_rules_that_is_a_file(tmp_path: Path) -> None:
    root = _payload_copy(tmp_path)
    rules = root / "methods/patched/payload/pypsa-eur/new/rules"
    shutil.rmtree(rules)
    rules.write_text("")

    specs, verdict = method_payload_specs(_bundle(["patched"]), root)

    assert specs == []
    fails = [f for f in verdict.findings if f.code == "payload-missing"]
    assert len(fails) == 1
    assert "new/rules" in fails[0].msg
