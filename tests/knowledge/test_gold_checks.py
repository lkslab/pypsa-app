"""Gold case validation, the JSON export and its CLI."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from knowledge import Knowledge, KnowledgeError, Policy, Registry, registry_root
from knowledge.cards import anchor_matches
from knowledge.gold_set import case_errors, export_gold
from tests.support.knowledge import FIXTURE_POLICY, FIXTURE_TREE, fixture_knowledge

ANCHOR = "ee7c6d86e475ee17a6af6d49ebf5ba8118b16723"


def _case(**over: object) -> dict:
    case: dict = {
        "id": "extra",
        "kind": "lookup",
        "question": "q",
        "cards": ["topics/alpha"],
    }
    case.update(over)
    return case


def _tree(tmp_path: Path, *cases: dict, stem: str = "topics") -> Knowledge:
    root = tmp_path / "tree"
    shutil.copytree(FIXTURE_TREE, root)
    path = root / "models" / "alpha" / "gold" / f"{stem}.yaml"
    path.parent.mkdir(exist_ok=True)
    doc = yaml.safe_load(path.read_text()) if path.exists() else {"cases": []}
    doc["cases"].extend(cases)
    path.write_text(yaml.safe_dump(doc))
    return Registry.open(root).knowledge("alpha")


def _errors(tmp_path: Path, *cases: dict, stem: str = "topics") -> list[str]:
    return case_errors(_tree(tmp_path, *cases, stem=stem))


def test_fixture_tree_has_no_case_errors() -> None:
    assert case_errors(fixture_knowledge()) == []


def test_missing_card_names_case_and_card(tmp_path: Path) -> None:
    errors = _errors(tmp_path, _case(cards=["topics/nope"]))
    assert len(errors) == 1
    assert errors[0].startswith("gold/topics/extra: topics/nope: ")


def test_missing_must_not_card_fails(tmp_path: Path) -> None:
    errors = _errors(tmp_path, _case(must_not=["methods/nope"]))
    assert any(e.startswith("gold/topics/extra: methods/nope: ") for e in errors)


def test_card_without_the_model_section_fails(tmp_path: Path) -> None:
    case = _case(id="uncovered-beta", cards=["topics/beta"])
    errors = _errors(tmp_path, case)
    assert any(
        e.startswith("gold/topics/uncovered-beta: topics/beta: ") for e in errors
    )


def test_unknown_section_fails(tmp_path: Path) -> None:
    fact = {"card": "topics/alpha", "section": "Nonsense", "claim": "c"}
    errors = _errors(tmp_path, _case(facts=[fact]))
    assert len(errors) == 1
    assert errors[0].startswith("gold/topics/extra: topics/alpha: ")
    assert "Nonsense" in errors[0]


def test_unknown_lever_key_fails(tmp_path: Path) -> None:
    case = _case(
        id="bad-key",
        kind="lookup",
        cards=["carriers/wind"],
        facts=[{"card": "carriers/wind", "key": "onwind", "claim": "c"}],
    )
    errors = _errors(tmp_path, case, stem="carriers")
    assert len(errors) == 1
    assert errors[0].startswith("gold/carriers/bad-key: carriers/wind: ")
    assert "onwind" in errors[0]


def test_topic_fact_takes_no_key(tmp_path: Path) -> None:
    fact = {"card": "topics/alpha", "key": "k", "claim": "c"}
    errors = _errors(tmp_path, _case(facts=[fact]))
    assert any("gold/topics/extra: topics/alpha: " in e for e in errors)


def test_duplicate_id_fails(tmp_path: Path) -> None:
    errors = _errors(tmp_path, _case(id="alpha-lookup"))
    assert len(errors) == 1
    assert errors[0].startswith("gold/topics/alpha-lookup: ")
    assert "duplicate" in errors[0]


def test_wrong_file_stem_fails(tmp_path: Path) -> None:
    errors = _errors(tmp_path, _case(), stem="methods")
    assert len(errors) == 1
    assert errors[0].startswith("gold/methods/extra: topics/alpha: ")


def test_data_quality_section_is_a_family_or_dataset(tmp_path: Path) -> None:
    def case(section: str) -> dict:
        return _case(
            id="dq",
            kind="data-quality",
            cards=["data_quality/DE"],
            facts=[{"card": "data_quality/DE", "section": section, "claim": "c"}],
        )

    assert _errors(tmp_path, case("jrc-idees"), stem="data_quality") == []
    shutil.rmtree(tmp_path / "tree")
    errors = _errors(tmp_path, case("nope"), stem="data_quality")
    assert len(errors) == 1
    assert errors[0].startswith("gold/data_quality/dq: data_quality/DE: ")


def test_a_fact_with_an_anchor_key_is_rejected_when_the_file_loads(
    tmp_path: Path,
) -> None:
    fact = {"card": "topics/alpha", "section": "Approach", "anchor": "x", "claim": "c"}
    handle = _tree(tmp_path, _case(facts=[fact]))
    with pytest.raises(KnowledgeError, match=r"gold/topics\.yaml"):
        case_errors(handle)


def test_registry_country_is_two_letters(tmp_path: Path) -> None:
    case = _case(
        id="reg-bad",
        kind="registry-filter",
        cards=[],
        queries=[{"table": "targets", "country": "DEU"}],
    )
    errors = _errors(tmp_path, case, stem="registry")
    assert len(errors) == 1
    assert errors[0].startswith("gold/registry/reg-bad: ")
    assert "DEU" in errors[0]


def test_registry_technology_resolves_with_a_policy(tmp_path: Path) -> None:
    pytest.importorskip("policy_registry")
    policy = Policy.open(registry_root())
    assert policy is not None
    case = _case(
        id="reg-tech",
        kind="registry-filter",
        cards=[],
        queries=[{"table": "targets", "country": "DE", "technology": "zzz-unknown"}],
    )
    handle = _tree(tmp_path, case, stem="registry")
    errors = case_errors(handle, policy)
    assert len(errors) == 1
    assert errors[0].startswith("gold/registry/reg-tech: ")
    assert "zzz-unknown" in errors[0]


def test_export_lists_cases_cards_and_a_stable_digest() -> None:
    export = export_gold(fixture_knowledge())
    again = export_gold(fixture_knowledge())
    assert [c.id for c in export.cases] == [
        "alpha-lookup",
        "de-targets",
        "wind-concept",
        "wind-levers",
    ]
    assert export.model == "alpha"
    assert export.cards["topics/alpha"].anchor == ANCHOR
    assert export.cards["data_quality/DE"].anchor is None
    assert "topics/beta" not in export.cards
    assert len(export.digest) == 64
    assert export.digest == again.digest


def test_export_keeps_the_json_shape_with_the_pin_as_fact_anchor() -> None:
    doc = json.loads(export_gold(fixture_knowledge()).model_dump_json())
    cases = {c["id"]: c for c in doc["cases"]}

    assert cases["alpha-lookup"]["model"] == "alpha"
    assert cases["alpha-lookup"]["facts"][0]["anchor"] == ANCHOR
    assert cases["de-targets"]["facts"][0]["anchor"] is None


def test_export_needs_a_model() -> None:
    with pytest.raises(KnowledgeError, match="needs a model"):
        export_gold(fixture_knowledge(None))


def test_export_maps_technology_aliases_with_a_policy() -> None:
    assert export_gold(fixture_knowledge()).technologies == {}
    policy = Policy.open(FIXTURE_POLICY)
    assert policy is not None
    techs = export_gold(fixture_knowledge(), policy).technologies
    assert techs["offwind"] == "wind_offshore"
    assert techs["offshore wind"] == "wind_offshore"
    assert techs["wind_offshore"] == "wind_offshore"


def test_export_raises_listing_the_errors(tmp_path: Path) -> None:
    handle = _tree(tmp_path, _case(cards=["topics/nope"]))
    with pytest.raises(KnowledgeError, match="gold/topics/extra: topics/nope"):
        export_gold(handle)


def _cli(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            *("-m", "knowledge.gold_set", "--model", "alpha"),
            *("--root", str(root)),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_prints_the_export_json() -> None:
    done = _cli(FIXTURE_TREE)
    assert done.returncode == 0, done.stderr
    doc = json.loads(done.stdout)
    assert doc["model"] == "alpha"
    assert len(doc["cases"]) == 4
    assert "topics/alpha" in doc["cards"]


def test_cli_exits_one_with_the_error_lines(tmp_path: Path) -> None:
    handle = _tree(tmp_path, _case(cards=["topics/nope"]))
    done = _cli(handle.root)
    assert done.returncode == 1
    assert "gold/topics/extra: topics/nope" in done.stderr
    assert done.stdout == ""


@pytest.mark.parametrize(
    ("ref", "cited", "expected"),
    [
        ("308c7397aa", "308c7397aa", True),
        ("308c7397aa", "308c739", True),
        ("308c7397", "308c7397aabbcc", True),
        ("308c7397aa", "ffffffff", False),
        ("308c7397aa", "308c73", False),
    ],
)
def test_anchor_matches(ref: str, cited: str, *, expected: bool) -> None:
    assert anchor_matches(ref, cited) is expected
