"""JSON Schemas of the card frontmatter, for editors.

`python -m knowledge.schema` rewrites the files under `schemas/`.
"""

import json
from pathlib import Path
from typing import Any

from knowledge.cards import CarrierFrontmatter, MethodFrontmatter, TopicFrontmatter

SCHEMA_DIR = Path(__file__).parent / "schemas"


def frontmatter_schemas() -> dict[str, dict[str, Any]]:
    """The frontmatter schema per card kind, keyed `topics`, `carriers`, `methods`."""
    return {
        "topics": TopicFrontmatter.model_json_schema(),
        "carriers": CarrierFrontmatter.model_json_schema(),
        "methods": MethodFrontmatter.model_json_schema(),
    }


def main() -> None:
    SCHEMA_DIR.mkdir(exist_ok=True)
    for kind, schema in frontmatter_schemas().items():
        (SCHEMA_DIR / f"{kind}.schema.json").write_text(
            json.dumps(schema, indent=2) + "\n"
        )


if __name__ == "__main__":
    main()
