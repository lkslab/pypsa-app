"""The fixture knowledge tree and the handles opened over it."""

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
