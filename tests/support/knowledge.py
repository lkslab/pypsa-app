"""The fixture knowledge tree and the handles opened over it."""

from pathlib import Path

from knowledge import Knowledge, Model, Policy

FIXTURE_TREE = Path(__file__).parent.parent / "fixtures" / "knowledge"
FIXTURE_POLICY = Path(__file__).parent.parent / "fixtures" / "policy"


def fixture_knowledge(model: Model = "pypsa-eur") -> Knowledge:
    """A `Knowledge` handle over the fixture tree."""
    handle = Knowledge.open(FIXTURE_TREE, model)
    assert handle is not None
    return handle


def fixture_policy() -> Policy:
    """A `Policy` handle over the fixture tables."""
    handle = Policy.open(FIXTURE_POLICY)
    assert handle is not None
    return handle
