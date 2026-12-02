"""The committed schemas equal what the models export."""

import json

from knowledge.schema import SCHEMA_DIR, frontmatter_schemas

KINDS = {
    "general-topics",
    "general-carriers",
    "general-methods",
    "model-topics",
    "model-carriers",
    "model-methods",
    "gold",
    "manifest",
    "config",
    "run",
    "general-quantities",
    "model-quantities",
}


def test_committed_schemas_equal_the_export() -> None:
    expected = frontmatter_schemas()
    assert set(expected) == KINDS
    for kind, schema in expected.items():
        path = SCHEMA_DIR / f"{kind}.schema.json"
        assert path.read_text() == json.dumps(schema, indent=2) + "\n", (
            f"{path.name} is stale; run `python -m knowledge.schema`"
        )


def test_no_other_schema_file_is_committed() -> None:
    names = {p.name.removesuffix(".schema.json") for p in SCHEMA_DIR.glob("*.json")}
    assert names == KINDS


def test_general_and_model_schemas_share_no_property() -> None:
    schemas = frontmatter_schemas()
    general = {
        name
        for kind, schema in schemas.items()
        if kind.startswith("general-")
        for name in schema["properties"]
    }
    model = {
        name
        for kind, schema in schemas.items()
        if kind.startswith("model-")
        for name in schema["properties"]
    }
    assert general
    assert model
    assert general & model == set()
