"""Citation checks between topics and methods, and references between entries."""

import shutil
from pathlib import Path

from knowledge import Knowledge, Registry, default_root
from tests.support.card_checks import citation_errors, reference_errors
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge


def _copy(tmp_path: Path) -> Knowledge:
    shutil.copytree(FIXTURE_TREE, tmp_path / "tree")
    return Registry.open(tmp_path / "tree").knowledge("alpha")


def test_fixture_tree_has_no_citation_errors() -> None:
    assert citation_errors(fixture_knowledge()) == []


def test_shipped_tree_has_no_citation_errors() -> None:
    handle = Registry.open(default_root()).knowledge("pypsa-eur")
    assert citation_errors(handle) == []


def test_a_cited_method_that_is_missing_names_the_topic(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    (handle.root / "general" / "methods" / "flat.md").unlink()
    errors = citation_errors(handle)
    assert any(e.startswith("topics/alpha/alpha: method flat:") for e in errors), errors


def test_an_uncited_method_names_the_method(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    for kind in ("general", "models/alpha"):
        text = (handle.root / kind / "methods" / "dir.md").read_text()
        (handle.root / kind / "methods" / "orphan.md").write_text(
            text.replace("id: dir", "id: orphan", 1)
        )
    assert citation_errors(handle) == ["methods/orphan/alpha: not cited by any topic"]


def test_fixture_and_shipped_trees_have_no_reference_errors() -> None:
    assert reference_errors(fixture_knowledge()) == []
    assert reference_errors(Registry.open(default_root()).knowledge("pypsa-eur")) == []


def test_reference_errors_name_each_broken_reference(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    base = handle.root / "models" / "alpha"
    config = base / "configs" / "alpha-base.yaml"
    config.write_text(
        config.read_text().replace(
            "provides: [system-cost]", "provides: [system-cost, wind-share, nope]"
        )
    )
    variant = base / "configs" / "alpha-variant.yaml"
    variant.write_text(
        variant.read_text().replace("based_on: alpha-base", "based_on: gone")
    )
    run = base / "runs" / "alpha-base.yaml"
    run.write_text(run.read_text().replace("config: alpha-base", "config: gone"))
    topic = handle.root / "general" / "topics" / "alpha.md"
    topic.write_text(
        topic.read_text().replace(
            "when_to_use:",
            "analysis: gone\nquantities: [{id: system-cost}, {id: nope}]\nwhen_to_use:",
        )
    )

    assert reference_errors(handle) == [
        "topics/alpha: quantity nope is not a quantity",
        "topics/alpha: analysis gone is not a method",
        "configs/alpha-base/alpha: provides wind-share, which has no recipe",
        "configs/alpha-base/alpha: provides nope, not a quantity",
        "configs/alpha-variant/alpha: based_on gone is not a config",
        "runs/alpha-base/alpha: config gone is not a config",
    ]
