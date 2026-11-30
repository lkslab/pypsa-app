"""The reader against the pypsa-eur cards shipped as package data.

A card edit that adds a field the models reject, or drops one they need, fails
here before it ships.
"""

import pytest

from knowledge import CARRIER_BOOKS, Knowledge, Model, default_root
from pypsa_app.backend.schemas.chart_inputs import GeometryQuery, GridQuery, TableQuery
from pypsa_app.backend.workflows.profile import PROFILES

MODELS: tuple[Model, ...] = ("pypsa-eur",)


def _open(model: Model) -> Knowledge:
    handle = Knowledge.open(default_root(), model)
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


def test_pypsa_eur_input_files_sit_under_the_run_resources():
    files = _open("pypsa-eur").input_files()

    assert files
    for file in files:
        assert file.path.startswith("resources/{run}/"), file.path


def test_pypsa_eur_input_queries_match_the_chart_schemas():
    schemas = {"grid": GridQuery, "geometry": GeometryQuery, "table": TableQuery}

    for file in _open("pypsa-eur").input_files():
        schemas[file.source].model_validate(file.query)
