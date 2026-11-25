"""The reader against the zygon-knowledge tree pinned in pins.toml.

A pin bump that adds a field the models reject, or drops one they need, fails
here before it ships. Skipped when the tree is not fetched (`make deps`), a failure
under REQUIRE_KNOWLEDGE_TESTS=1.
"""

from pathlib import Path

import pytest

from knowledge import CARRIER_BOOKS, MODELS, TABLES, Knowledge, Model, Policy
from pypsa_app.backend.schemas.chart_inputs import GeometryQuery, GridQuery, TableQuery
from pypsa_app.backend.settings import KNOWLEDGE_ROOT
from pypsa_app.backend.workflows.profile import PROFILES

pytestmark = pytest.mark.knowledge

REPO_ROOT = Path(__file__).resolve().parents[2]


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
    lines = (REPO_ROOT / ".dockerignore").read_text().splitlines()
    prefix = "!src/pypsa_app/knowledge/"
    reincluded = [
        line.removeprefix(prefix) for line in lines if line.startswith(prefix)
    ]
    checkout_tree = REPO_ROOT / "src" / "pypsa_app" / "knowledge"
    directories = {
        path.parent.relative_to(checkout_tree).as_posix()
        for pattern in (
            "carriers/*/*.yaml",
            "data_quality/*/countries/*.yaml",
            "methods/*/spec.yaml",
        )
        for path in checkout_tree.glob(pattern)
    }

    assert directories
    for directory in sorted(directories):
        assert any(line.startswith(f"{directory}/") for line in reincluded), directory


def test_pypsa_eur_input_files_sit_under_the_run_resources():
    files = _open("pypsa-eur").input_files()

    assert files
    for file in files:
        assert file.path.startswith("resources/{run}/"), file.path


def test_pypsa_eur_input_queries_match_the_chart_schemas():
    schemas = {"grid": GridQuery, "geometry": GeometryQuery, "table": TableQuery}

    for file in _open("pypsa-eur").input_files():
        schemas[file.source].model_validate(file.query)
