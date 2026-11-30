"""Citation checks between topics and methods."""

import shutil
from pathlib import Path

from knowledge import Knowledge, default_root
from tests.support.card_checks import citation_errors


def _copy(tmp_path: Path) -> Knowledge:
    for kind in ("topics", "methods"):
        shutil.copytree(default_root() / kind, tmp_path / kind)
    handle = Knowledge.open(tmp_path, "pypsa-eur")
    assert handle is not None
    return handle


def test_shipped_tree_has_no_citation_errors() -> None:
    handle = Knowledge.open(default_root(), "pypsa-eur")
    assert handle is not None
    assert citation_errors(handle) == []


def test_a_cited_method_that_is_missing_names_the_topic(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    (tmp_path / "methods" / "co2-budget.md").unlink()
    errors = citation_errors(handle)
    assert any(
        e.startswith("topics/capacity-expansion/pypsa-eur: method co2-budget:")
        for e in errors
    )


def test_an_uncited_method_names_the_method(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    text = (tmp_path / "methods" / "co2-budget.md").read_text()
    (tmp_path / "methods" / "orphan.md").write_text(
        text.replace("id: co2-budget", "id: orphan", 1)
    )
    assert citation_errors(handle) == [
        "methods/orphan/pypsa-eur: not cited by any topic"
    ]
