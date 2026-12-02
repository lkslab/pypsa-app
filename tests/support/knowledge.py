"""The fixture knowledge tree and the handles opened over it."""

import shutil
from pathlib import Path

from knowledge import Knowledge, Policy, Registry, default_root

FIXTURE_TREE = Path(__file__).parent.parent / "fixtures" / "knowledge"
FIXTURE_POLICY = Path(__file__).parent.parent / "fixtures" / "policy"


def fixture_knowledge(model: str | None = "alpha") -> Knowledge:
    """A `Knowledge` handle over the fixture tree, opened through `Registry`."""
    return Registry.open(FIXTURE_TREE).knowledge(model)


def real_knowledge(model: str) -> Knowledge:
    """A `Knowledge` handle over the shipped tree, opened through `Registry`."""
    return Registry.open(default_root()).knowledge(model)


def fixture_policy() -> Policy:
    """A `Policy` handle over the fixture tables."""
    handle = Policy.open(FIXTURE_POLICY)
    assert handle is not None
    return handle


def two_model_tree(tmp_path: Path) -> Path:
    """The fixture tree copied, plus a model beta cloned from alpha's manifest."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    alpha = (root / "models" / "alpha" / "model.yaml").read_text()
    beta = root / "models" / "beta"
    beta.mkdir()
    (beta / "model.yaml").write_text(
        alpha.replace("id: alpha", "id: beta")
        .replace("display_name: Alpha", "display_name: Beta")
        .replace("alpha.git", "beta.git")
    )
    return root
