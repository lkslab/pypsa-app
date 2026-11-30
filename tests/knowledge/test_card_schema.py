"""The committed frontmatter schemas equal what the models export."""

import json

from knowledge.schema import SCHEMA_DIR, frontmatter_schemas


def test_committed_schemas_equal_the_export() -> None:
    expected = frontmatter_schemas()
    assert set(expected) == {"topics", "carriers", "methods", "gold"}
    for kind, schema in expected.items():
        path = SCHEMA_DIR / f"{kind}.schema.json"
        assert path.read_text() == json.dumps(schema, indent=2) + "\n", (
            f"{path.name} is stale; run `python -m knowledge.schema`"
        )
