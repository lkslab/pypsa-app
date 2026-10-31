"""The reader against the pinned zygon-knowledge submodule.

A pin bump that adds a field the models reject, or drops one they need, fails
here before it ships. Skipped when the submodule is not fetched, a failure
under REQUIRE_KNOWLEDGE_TESTS=1.
"""

import pytest

from knowledge import CARRIER_BOOKS, MODELS, TABLES, Knowledge, Model, Policy
from pypsa_app.backend.settings import KNOWLEDGE_ROOT
from pypsa_app.backend.workflows.profile import PROFILES

pytestmark = pytest.mark.knowledge


def _open(model: Model) -> Knowledge:
    handle = Knowledge.open(KNOWLEDGE_ROOT, model)
    assert handle is not None
    return handle


@pytest.mark.parametrize("model", MODELS)
def test_every_card_kind_parses_for_the_model(model: Model):
    handle = _open(model)

    assert handle.topics()
    carriers = handle.carriers()
    assert {carrier.book for carrier in carriers} == set(CARRIER_BOOKS)
    for carrier in carriers:
        for section in carrier.models:
            assert section.boundary, carrier.id
    assert handle.methods()
    assert handle.data_quality_cards()


@pytest.mark.parametrize("model", MODELS)
def test_the_model_has_one_anchor(model: Model):
    refs = set(_open(model).anchors().values())

    assert len(refs) == 1, sorted(refs)
    pinned = {p.pinned_ref for p in PROFILES.values() if p.knowledge_model == model}
    if pinned:
        assert refs == pinned


def test_policy_registry_reads_from_the_policy_tree():
    policy = Policy.open(KNOWLEDGE_ROOT)

    assert policy is not None
    assert set(policy.coverage("DE")) == set(TABLES)


def test_dockerignore_reincludes_every_read_set_directory():
    """Docker only walks a `**`-excluded directory some `!` line names literally."""
    repo = KNOWLEDGE_ROOT.parents[2]
    lines = (repo / ".dockerignore").read_text().splitlines()
    prefix = "!src/pypsa_app/knowledge/"
    reincluded = [
        line.removeprefix(prefix) for line in lines if line.startswith(prefix)
    ]
    directories = {
        path.parent.relative_to(KNOWLEDGE_ROOT).as_posix()
        for pattern in (
            "carriers/*/*.yaml",
            "data_quality/*/countries/*.yaml",
            "methods/*/spec.yaml",
        )
        for path in KNOWLEDGE_ROOT.glob(pattern)
    }

    assert directories
    for directory in sorted(directories):
        assert any(line.startswith(f"{directory}/") for line in reincluded), directory
