"""The binding seam: file-bound or network-bound is the schema's own field and
the registry's `binds`, never an isinstance over variants.
"""

import ast
from pathlib import Path

import pytest

from pypsa_app.backend.schemas.charts import CHART_VARIANTS
from pypsa_app.backend.services.charts.definition import source_of
from pypsa_app.backend.services.charts.registry import SOURCES
from tests.structure.walker import names_and_attrs_of, parse

BACKEND = Path(__file__).resolve().parents[2] / "src" / "pypsa_app" / "backend"
SEAM_FILES = [
    "services/charts/render.py",
    "services/charts/registry.py",
    "services/charts/definition.py",
    "services/charts/bind.py",
    "schemas/directive.py",
    "services/boards/service.py",
]
# Joined, so a grep for the deleted names stays empty.
DELETED_NAMES = {"is_file" + "_bound", "FILE" + "_VARIANTS"}
FILE_VARIANT_NAMES = {"GridChart", "GeometryChart", "TableChart"}


def _variants() -> dict[str, type]:
    return {source_of(v): v for v in CHART_VARIANTS}


@pytest.mark.parametrize("rel", SEAM_FILES)
def test_the_seam_files_name_no_file_variant_test(rel: str) -> None:
    path = BACKEND / rel
    assert not DELETED_NAMES & names_and_attrs_of(path)
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "isinstance":
            named = {n.id for n in ast.walk(node.args[1]) if isinstance(n, ast.Name)}
            assert not named & FILE_VARIANT_NAMES, f"{rel}:{node.lineno}"


def test_every_source_binds_the_field_its_variant_carries() -> None:
    variants = _variants()
    for name, source in SOURCES.items():
        fields = variants[name].model_fields
        assert ("files" in fields) == (source.binds == "files")
        assert ("networks" in fields) == (source.binds == "records")
