"""JSON Schemas of the card frontmatter and gold files, for editors.

`python -m knowledge.schema` rewrites the files under `schemas/`.
"""

import json
from pathlib import Path
from typing import Any

from knowledge.cards import CarrierFrontmatter, MethodFrontmatter, TopicFrontmatter
from knowledge.gold import GoldFile

SCHEMA_DIR = Path(__file__).parent / "schemas"


def frontmatter_schemas() -> dict[str, dict[str, Any]]:
    """The schema per kind: `topics`, `carriers`, `methods` frontmatter and `gold`."""
    return {
        "topics": TopicFrontmatter.model_json_schema(),
        "carriers": CarrierFrontmatter.model_json_schema(),
        "methods": MethodFrontmatter.model_json_schema(),
        "gold": GoldFile.model_json_schema(),
    }


def main() -> None:
    SCHEMA_DIR.mkdir(exist_ok=True)
    for kind, schema in frontmatter_schemas().items():
        (SCHEMA_DIR / f"{kind}.schema.json").write_text(
            json.dumps(schema, indent=2) + "\n"
        )


if __name__ == "__main__":
    main()
