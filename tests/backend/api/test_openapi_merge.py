"""`fold_mode_pairs` keeps the public component names of recursive models stable."""

from pydantic import TypeAdapter

from pypsa_app.backend.api.openapi_merge import fold_mode_pairs
from pypsa_app.backend.schemas.charts import ChartDefinition


def _spec() -> dict:
    ref = "#/components/schemas/"
    return {
        "paths": {"/x": {"$ref": f"{ref}A-Input"}},
        "components": {
            "schemas": {
                "A-Input": {"items": {"$ref": f"{ref}A-Input"}, "type": "array"},
                "A-Output": {"items": {"$ref": f"{ref}A-Output"}, "type": "array"},
                "B-Input": {"type": "object"},
                "B-Output": {"type": "object", "required": ["x"]},
            }
        },
    }


def test_pairs_of_one_shape_fold_and_differing_pairs_stay() -> None:
    spec = fold_mode_pairs(_spec())
    schemas = spec["components"]["schemas"]
    assert set(schemas) == {"A", "B-Input", "B-Output"}
    assert schemas["A"]["items"] == {"$ref": "#/components/schemas/A"}
    assert spec["paths"]["/x"] == {"$ref": "#/components/schemas/A"}


def test_an_unset_presentation_is_left_out_of_a_dump() -> None:
    adapter = TypeAdapter(ChartDefinition)
    chart = adapter.validate_python({"source": "cost_treemap", "networks": ["n"]})
    assert "style" not in adapter.dump_python(chart, mode="json")
    assert "echarts" not in adapter.dump_python(chart, mode="json")
    styled = adapter.validate_python(
        {"source": "cost_treemap", "networks": ["n"], "echarts": {"animation": False}}
    )
    assert adapter.dump_python(styled, mode="json")["echarts"] == {"animation": False}
