"""JSON Schemas of the cards, manifest and gold files, for editors.

`python -m knowledge.schema` rewrites the files under `schemas/` and deletes the
ones it no longer exports.
"""

import json
from pathlib import Path
from typing import Any

from knowledge.cards import (
    CarrierFrontmatter,
    CarrierSection,
    MethodFrontmatter,
    MethodSection,
    TopicFrontmatter,
    TopicSection,
)
from knowledge.gold import GoldFile
from knowledge.manifest import Manifest
from knowledge.quantities import QuantityFile, RecipeFile
from knowledge.runs import ConfigEntry, RunEntry

SCHEMA_DIR = Path(__file__).parent / "schemas"


def frontmatter_schemas() -> dict[str, dict[str, Any]]:
    """The schema per file name stem: general and model card frontmatter, `gold`,
    `manifest`, the model's `config` and `run` entries, and the quantity files."""
    return {
        "general-topics": TopicFrontmatter.model_json_schema(),
        "general-carriers": CarrierFrontmatter.model_json_schema(),
        "general-methods": MethodFrontmatter.model_json_schema(),
        "model-topics": TopicSection.model_json_schema(),
        "model-carriers": CarrierSection.model_json_schema(),
        "model-methods": MethodSection.model_json_schema(),
        "gold": GoldFile.model_json_schema(),
        "manifest": Manifest.model_json_schema(),
        "config": ConfigEntry.model_json_schema(),
        "run": RunEntry.model_json_schema(),
        "general-quantities": QuantityFile.model_json_schema(),
        "model-quantities": RecipeFile.model_json_schema(),
    }


def main() -> None:
    SCHEMA_DIR.mkdir(exist_ok=True)
    schemas = frontmatter_schemas()
    for stale in SCHEMA_DIR.glob("*.schema.json"):
        if stale.name.removesuffix(".schema.json") not in schemas:
            stale.unlink()
    for kind, schema in schemas.items():
        (SCHEMA_DIR / f"{kind}.schema.json").write_text(
            json.dumps(schema, indent=2) + "\n"
        )


if __name__ == "__main__":
    main()
